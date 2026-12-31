import datetime
import logging
import sys
import tempfile
import threading
import traceback
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from functools import lru_cache
from itertools import chain
from pathlib import Path
from pickle import dumps, loads
from typing import Any
from uuid import uuid4

import fsspec
import requests
import s3fs
from multimethod import multimethod as singledispatchmethod
from pqdm.threads import pqdm
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)
from typing_extensions import deprecated

import earthaccess

from ._access import AccessType, CanonicalAccessType, normalize_access
from .auth import Auth
from .daac import DAAC_TEST_URLS, find_provider
from .exceptions import DownloadFailure, EulaNotAccepted
from .results import DataGranule
from .search import DataCollectionsQuery
from .utils._validation import raise_for_mixed_providers

logger = logging.getLogger(__name__)

_HTTP_SUCCESS_CODES = range(200, 300)
_HTTP_CLIENT_ERROR_CODES = range(400, 500)
_HTTP_SERVER_ERROR_CODES = range(500, 600)
_HTTP_NO_AUTH_CODES = {401, 403}
_S3_CREDENTIALS_EXPIRY_MINUTES = 55


def _is_interactive() -> bool:
    """Detect if earthaccess is being used in an interactive session.
    Interactive sessions include Jupyter Notebooks, IPython REPL, and default Python REPL.
    """
    try:
        from IPython import (  # type: ignore[import-not-found]  # noqa: PLC0415
            get_ipython,
        )

        # IPython Notebook or REPL:
        if get_ipython() is not None:
            return True
    except ImportError:
        pass

    # Python REPL
    return hasattr(sys, "ps1")


class EarthAccessFile:
    """Handle for a file-like object pointing to an on-prem or Earthdata Cloud granule."""

    def __init__(
        self,
        f: fsspec.spec.AbstractBufferedFile,
        granule: DataGranule,
    ) -> None:
        """EarthAccessFile connects an Earthdata search result with an open file-like object.

        The class implements custom serialization, but otherwise passes all attribute and method calls
        directly to the file-like object given during initialization. An instance of
        this class can be treated like that file-like object itself.

        Note that `type()` applied to an instance of this class is expected to disagree with
        the `__class__` attribute on the instance.

        Parameters:
            f: a file-like object
            granule: a granule search result
        """
        self.f = f
        self.granule = granule

    def __getattribute__(self, name: str) -> Any:
        # use super().__getattribute__ to avoid infinite recursion
        if (name in EarthAccessFile.__dict__) or (name in self.__dict__):
            # accessing our attributes
            return super().__getattribute__(name)
        # access proxied attributes
        proxy = super().__getattribute__("f")
        return getattr(proxy, name)

    def __reduce_ex__(self, protocol: Any) -> Any:
        return make_instance, (
            self.__class__,
            self.granule,
            earthaccess.__auth__,
            dumps(self.f),
        )

    def __repr__(self) -> str:
        return repr(self.f)


def _optimal_fsspec_block_size(file_size: int) -> int:
    """Determine the optimal block size based on file size.
    Note: we could even be smarter if we know the chunk sizes of the variables
    we need to cache, e.g. using the `dmrpp` file and the `wellknownparts` cache type.

    Block sizes are adjusted by file size:

    - <100MB:         4MB
    - >=100MB, <1GB:  8MB
    - >=1GB:         16MB

    Parameters:
        file_size (int): Size of the file in bytes.

    Returns:
        block_size (int): Optimal block size in bytes.
    """
    if file_size < 100 * 1024 * 1024:
        block_size = 4 * 1024 * 1024
    elif 100 * 1024 * 1024 <= file_size < 1024 * 1024 * 1024:
        block_size = 8 * 1024 * 1024
    else:
        block_size = 16 * 1024 * 1024

    return block_size


def _open_files(
    url_mapping: Mapping[str, DataGranule | None],
    fs: fsspec.AbstractFileSystem,
    *,
    pqdm_kwargs: Mapping[str, Any] | None = None,
    open_kwargs: dict[str, Any] | None = None,
) -> list[fsspec.spec.AbstractBufferedFile]:
    def multi_thread_open(data: tuple[str, DataGranule | None]) -> EarthAccessFile:
        url, granule = data
        f_size = fs.info(url)["size"]
        default_cache_type = "background"  # block cache with background fetching
        default_block_size = _optimal_fsspec_block_size(f_size)

        open_kw = (open_kwargs or fsspec.config.conf or {}).copy()

        open_kw.setdefault("cache_type", default_cache_type)
        open_kw.setdefault("block_size", default_block_size)

        f = fs.open(url, **open_kw)
        return EarthAccessFile(f, granule)  # type: ignore[arg-type]

    # this {#n_jobs} is for the unittests as this method is not public and pqdm will have values at this point
    return pqdm(
        url_mapping.items(),
        multi_thread_open,
        **(pqdm_kwargs or {"n_jobs": 8}),
    )


def make_instance(
    _cls: Any,
    granule: DataGranule,
    auth: Auth,
    data: Any,
) -> EarthAccessFile:
    # Attempt to re-authenticate
    if not earthaccess.__auth__.authenticated:
        earthaccess.__auth__ = auth
        earthaccess.login()

    # Restore the original serialized file state so multi-file granules and
    # file handles created from raw URLs keep pointing at the correct object.
    # Access is explicit, so do not switch protocols based on the worker's
    # environment.
    return EarthAccessFile(loads(data), granule)  # noqa: S301


def _get_url_granule_mapping(
    granules: list[DataGranule],
    access: AccessType,
) -> Mapping[str, DataGranule]:
    """Construct a mapping between file urls and granules."""
    url_mapping = {}
    for granule in granules:
        for url in granule.data_links(access=access):
            url_mapping[url] = granule
    return url_mapping


_S3_ACCESS_HINT = (
    "Direct S3 access only works from AWS us-west-2; use access='https' elsewhere."
)


def _raise_for_missing_links(
    granules: list[DataGranule],
    access: CanonicalAccessType,
) -> None:
    """Raise when any granule has no data links for the requested access mode."""
    missing: list[str] = []
    missing_https_with_s3: list[str] = []
    for granule in granules:
        if granule.data_links(access=access):
            continue
        concept_id = granule["meta"].get("concept-id", "<unknown>")
        if access == "https" and granule.data_links(access="s3"):
            missing_https_with_s3.append(concept_id)
        else:
            missing.append(concept_id)

    if missing_https_with_s3:
        msg = " ".join(
            f"Granule {concept_id} has no HTTPS data links; it offers S3 links, "
            "retry with access='s3'."
            for concept_id in missing_https_with_s3
        )
        raise ValueError(msg)

    if missing:
        msg = " ".join(
            f"Granule {concept_id} has no {access.upper()} data links."
            for concept_id in missing
        )
        raise ValueError(msg)


@contextmanager
def _sibling_tempfile(sibling: Path) -> Generator[Path, None, None]:
    """Save the file to a temporary name in case of incomplete download.
    Temp file is in the same directory to guarantee atomic replacement,
    and is automatically removed upon exit of the context manager if the
    download raises an exception.
    """
    # Make sure the sibling file's parent directory exists.  This is thread-
    # safe, as mkdir is atomic, and only one thread will succeed in making the
    # directory if it does not already exist.  Others succeed due to exist_ok.
    sibling.parent.mkdir(parents=True, exist_ok=True)

    temp_fh = tempfile.NamedTemporaryFile(  # noqa: SIM115
        dir=sibling.parent,
        prefix="partial_",  # In case auto-delete fails, make it obvious to users
        delete=False,
    )
    temp_path = Path(temp_fh.name)

    try:
        # On some systems, a process can't have two handles open for writing to the same file,
        # so we need to close the file (hence why we don't "delete_on_close" above).
        temp_fh.close()
        yield temp_path
        # Atomically rename successful uses of the temporary file
        temp_path.replace(sibling)
    except Exception:
        # Something went terribly wrong. Clean up if we can.
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                # Swallow this exception. Not critical, just warn.
                logger.warning("Could not remove temporary file: %s", temp_path)
        raise


class Store:
    """Store class to access granules on-prem or in the cloud."""

    def __init__(self, auth: Any, pre_authorize: bool = False) -> None:  # noqa: FBT001, FBT002
        """Store is the class to access data.

        Parameters:
            auth: Auth instance to download and access data.
        """
        self.thread_locals = threading.local()
        if auth.authenticated is True:
            self.auth = auth
            self._s3_credentials: dict[
                tuple,
                tuple[datetime.datetime, dict[str, str]],
            ] = {}
            oauth_profile = f"https://{auth.system.edl_hostname}/profile"
            # sets the initial URS cookie
            self._requests_cookies: dict[str, Any] = {}
            self.set_requests_session(oauth_profile)
            if pre_authorize:
                # collect cookies from other DAACs
                for url in DAAC_TEST_URLS:
                    self.set_requests_session(url)

        else:
            logger.warning("The current session is not authenticated with NASA")
            self.auth = None

    def _derive_concept_provider(self, concept_id: str | None = None) -> str:
        if concept_id is not None:
            return concept_id.split("-")[1]
        return ""

    def _derive_daac_provider(self, daac: str) -> str | None:
        return find_provider(daac, True)  # noqa: FBT003

    def _is_cloud_collection(self, concept_id: list[str]) -> bool:
        collection = DataCollectionsQuery(self.auth).concept_id(concept_id).get()
        return len(collection) > 0 and "s3-links" in collection[0]["meta"]

    def _own_s3_credentials(self, links: list[dict[str, Any]]) -> str | None:
        for link in links:
            if "/s3credentials" in link["URL"]:
                return link["URL"]
        return None

    def set_requests_session(self, url: str, method: str = "get") -> None:
        """Sets up a `requests` session with bearer tokens that are used by CMR.

        Mainly used to get the authentication cookies from different DAACs and URS.
        This HTTPS session can be used to download granules if we want to use a direct,
        lower level API.

        Parameters:
            url: used to test the credentials and populate the class auth cookies
            method: HTTP method to test, default: "GET"
        """
        if not hasattr(self, "_http_session"):
            self._http_session = self.auth.get_session()

        resp = self._http_session.request(method, url, allow_redirects=True)

        if resp.status_code in _HTTP_CLIENT_ERROR_CODES:
            new_session = requests.Session()
            resp_req = new_session.request(
                method,
                url,
                allow_redirects=True,
                cookies=self._requests_cookies,
            )
            if resp_req.status_code in _HTTP_CLIENT_ERROR_CODES:
                resp.raise_for_status()
            else:
                self._requests_cookies.update(new_session.cookies.get_dict())
        elif resp.status_code in _HTTP_SUCCESS_CODES:
            self._requests_cookies = self._http_session.cookies.get_dict()
        else:
            resp.raise_for_status()

    @deprecated("Use get_s3_filesystem instead")
    def get_s3fs_session(
        self,
        daac: str | None = None,
        concept_id: str | None = None,
        provider: str | None = None,
        endpoint: str | None = None,
    ) -> s3fs.S3FileSystem:
        """Returns a s3fs instance for a given cloud provider / DAAC.

        Parameters:
           daac: any of the DAACs, e.g. NSIDC, PODAAC
           provider: a data provider if we know them, e.g. PODAAC -> POCLOUD
           endpoint: pass the URL for the credentials directly

        Returns:
           An `s3fs.S3FileSystem` authenticated for reading in-region in us-west-2 for 1 hour.
        """
        return self.get_s3_filesystem(daac, concept_id, provider, endpoint)

    def get_s3_filesystem(  # noqa: C901
        self,
        daac: str | None = None,
        concept_id: str | None = None,
        provider: str | None = None,
        endpoint: str | None = None,
    ) -> s3fs.S3FileSystem:
        """Return an `s3fs.S3FileSystem` instance for a given cloud provider / DAAC.

        Parameters:
            daac: any of the DAACs, e.g. NSIDC, PODAAC
            provider: a data provider if we know them, e.g. PODAAC -> POCLOUD
            endpoint: pass the URL for the credentials directly

        Returns:
            a s3fs file instance
        """
        if self.auth is None:
            msg = "A valid Earthdata login instance is required to retrieve S3 credentials"
            raise ValueError(msg)
        if not any([concept_id, daac, provider, endpoint]):
            msg = (
                "At least one of the concept_id, daac, provider or endpoint"
                "parameters must be specified. "
            )
            raise ValueError(msg)

        if concept_id is not None:
            provider = self._derive_concept_provider(concept_id)

        # Get existing S3 credentials if we already have them
        location = (
            daac,
            provider,
            endpoint,
        )  # Identifier for where to get S3 credentials from
        need_new_creds = False
        try:
            dt_init, creds = self._s3_credentials[location]
        except KeyError:
            need_new_creds = True
        else:
            # If cached credentials are expired, invalidate the cache
            delta = datetime.datetime.now(tz=datetime.UTC) - dt_init
            if round(delta.seconds / 60, 2) > _S3_CREDENTIALS_EXPIRY_MINUTES:
                need_new_creds = True
                self._s3_credentials.pop(location)

        if need_new_creds:
            # Don't have existing valid S3 credentials, so get new ones
            now = datetime.datetime.now(tz=datetime.UTC)
            if endpoint is not None:
                creds = self.auth.get_s3_credentials(endpoint=endpoint)
            elif daac is not None:
                creds = self.auth.get_s3_credentials(daac=daac)
            elif provider is not None:
                creds = self.auth.get_s3_credentials(provider=provider)
            # Include new credentials in the cache
            self._s3_credentials[location] = now, creds

        return s3fs.S3FileSystem(
            key=creds["accessKeyId"],
            secret=creds["secretAccessKey"],
            token=creds["sessionToken"],
        )

    @lru_cache  # noqa:B019
    def get_fsspec_session(self) -> fsspec.AbstractFileSystem:
        """Returns a fsspec HTTPS session with bearer tokens that are used by CMR.

        This HTTPS session can be used to download granules if we want to use a direct,
        lower level API.

        Returns:
            fsspec HTTPFileSystem (aiohttp client session)
        """
        token = self.auth.token["access_token"]
        client_kwargs = {
            "headers": {"Authorization": f"Bearer {token}"},
            # This is important! If we trust the env and send a bearer token,
            # auth will fail!
            "trust_env": False,
        }
        return fsspec.filesystem("https", client_kwargs=client_kwargs)

    def get_requests_session(self) -> requests.Session:
        """Returns a requests HTTPS session with bearer tokens that are used by CMR.

        This HTTPS session can be used to download granules if we want to use a direct,
        lower level API.

        Returns:
            requests Session
        """
        if hasattr(self, "_http_session"):
            return self._http_session
        msg = "The requests session hasn't been set up yet."
        raise AttributeError(msg)

    def open(  # noqa: PLR0913
        self,
        granules: list[str] | list[DataGranule],
        provider: str | None = None,
        *,
        access: AccessType | None = "https",
        show_progress: bool | None = None,
        credentials_endpoint: str | None = None,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        open_kwargs: dict[str, Any] | None = None,
    ) -> list[fsspec.spec.AbstractBufferedFile]:
        """Returns a list of file-like objects that can be used to access files
        hosted on S3 or HTTPS by third party libraries like xarray.

        Parameters:
            granules: a list of granule instances **or** list of URLs, e.g. `s3://some-granule`.
                If a list of URLs is passed, we need to specify the data provider.
            provider: e.g. POCLOUD, NSIDC_CPRD, etc.
            access: access method, either `"https"` (default) or `"s3"`.
                When URLs are provided, their scheme takes precedence.
            show_progress: whether or not to display a progress bar. If not specified, defaults to `True` for interactive sessions
                (i.e., in a notebook or a python REPL session), otherwise `False`.
            credentials_endpoint: S3 credentials endpoint
            pqdm_kwargs: Additional keyword arguments to pass to pqdm, a parallel processing library.
                See pqdm documentation for available options. Default is to use immediate exception behavior.
            open_kwargs: Additional keyword arguments to pass to `fsspec.open`, such as `cache_type` and `block_size`.
                Defaults to the `background` cache type (a block cache that also fetches the next block in the
                background) with a block size determined by the file size (4 to 16MB).

        Returns:
            A list of "file pointers" to remote (i.e. `s3://` or `https://`) files.
        """
        if show_progress is None:
            show_progress = _is_interactive()

        pqdm_kwargs = {
            "exception_behaviour": "immediate",
            "n_jobs": 8,
            "disable": not show_progress,
            **(pqdm_kwargs or {}),
        }
        if len(granules):
            return self._open(
                granules,
                provider,
                access=normalize_access(access),
                credentials_endpoint=credentials_endpoint,
                pqdm_kwargs=pqdm_kwargs,
                open_kwargs=open_kwargs,
            )
        return []

    @singledispatchmethod
    def _open(  # noqa: PLR0913
        self,
        granules: list[str] | list[DataGranule],
        provider: str | None = None,
        *,
        access: CanonicalAccessType = "https",
        credentials_endpoint: str | None = None,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        open_kwargs: dict[str, Any] | None = None,
    ) -> list[Any]:
        msg = "granules should be a list of DataGranule or URLs"
        raise NotImplementedError(msg)

    @_open.register
    def _open_granules(  # noqa: PLR0913
        self,
        granules: list[DataGranule],
        provider: str | None = None,
        *,
        access: CanonicalAccessType = "https",
        credentials_endpoint: str | None = None,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        open_kwargs: dict[str, Any] | None = None,
    ) -> list[Any]:
        total_size = round(sum([granule._size for granule in granules]) / 1024, 2)  # noqa: SLF001
        logger.info(
            "Opening %s granules, approx size: %s GB",
            len(granules),
            total_size,
        )

        if self.auth is None:
            msg = "A valid Earthdata login instance is required to retrieve credentials"
            raise ValueError(msg)

        _raise_for_missing_links(granules, access)

        if access == "s3":
            raise_for_mixed_providers(granules, "with access='s3'")
            url_mapping = _get_url_granule_mapping(granules, access="s3")
            provider = granules[0]["meta"]["provider-id"]
            endpoint = credentials_endpoint or self._own_s3_credentials(
                granules[0]["umm"]["RelatedUrls"],
            )
            if endpoint is not None:
                logger.info("using endpoint: %s", endpoint)
                s3_fs = self.get_s3_filesystem(endpoint=endpoint)
            else:
                logger.info("using provider: %s", provider)
                s3_fs = self.get_s3_filesystem(provider=provider)

            try:
                return _open_files(
                    url_mapping,
                    fs=s3_fs,
                    pqdm_kwargs=pqdm_kwargs,
                    open_kwargs=open_kwargs,
                )
            except Exception as e:
                msg = (
                    "An exception occurred while trying to access remote files on S3. "
                    "Check that S3 access is available for the requested granules. "
                    f"{_S3_ACCESS_HINT} "
                    f"Exception: {traceback.format_exc()}"
                )
                raise RuntimeError(msg) from e

        url_mapping = _get_url_granule_mapping(granules, access="https")
        return self._open_urls_https(
            url_mapping,
            pqdm_kwargs=pqdm_kwargs,
            open_kwargs=open_kwargs,
        )

    @_open.register
    def _open_urls(  # noqa: PLR0913
        self,
        granules: list[str],
        provider: str | None = None,
        *,
        access: CanonicalAccessType = "https",  # noqa: ARG002
        credentials_endpoint: str | None = None,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        open_kwargs: dict[str, Any] | None = None,
    ) -> list[Any]:
        if not isinstance(granules[0], str) or not (
            granules[0].startswith("s3") or granules[0].startswith("http")
        ):
            msg = (
                f"Schema for {granules[0]} is not recognized, must be an HTTP or S3 URL"
            )
            raise ValueError(msg)
            # TODO: method to derive the DAAC from url?

        if self.auth is None:
            msg = "A valid Earthdata login instance is required to retrieve S3 credentials"
            raise ValueError(msg)

        url_mapping: Mapping[str, None] = dict.fromkeys(granules)
        if granules[0].startswith("s3"):
            if provider is None and credentials_endpoint is None:
                msg = "Opening s3:// URLs requires provider= or credentials_endpoint=."
                raise ValueError(msg)

            if provider is not None:
                s3_fs = self.get_s3_filesystem(provider=provider)
            else:
                s3_fs = self.get_s3_filesystem(endpoint=credentials_endpoint)
            try:
                return _open_files(
                    url_mapping,
                    fs=s3_fs,
                    pqdm_kwargs=pqdm_kwargs,
                    open_kwargs=open_kwargs,
                )
            except Exception as e:
                msg = (
                    "An exception occurred while trying to access remote files on S3. "
                    "Check that S3 access is available for the requested granules. "
                    f"{_S3_ACCESS_HINT} "
                    f"Exception: {traceback.format_exc()}"
                )
                raise RuntimeError(msg) from e

        return self._open_urls_https(
            url_mapping,
            pqdm_kwargs=pqdm_kwargs,
            open_kwargs=open_kwargs,
        )

    def get(  # noqa: PLR0913
        self,
        granules: list[DataGranule] | list[str],
        local_path: Path | str | None = None,
        provider: str | None = None,
        threads: int = 8,
        *,
        access: AccessType | None = "https",
        credentials_endpoint: str | None = None,
        show_progress: bool | None = None,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        force: bool = False,
    ) -> list[Path]:
        """Retrieves data granules from a remote storage system.

           By default, data are downloaded over HTTPS. Set `access="s3"` to
           download directly from S3.

        Parameters:
            granules: A list of granules(DataGranule) instances or a list of granule links (HTTP).
            local_path: Local directory to store the remote data granules.  If not
                supplied, defaults to a subdirectory of the current working directory
                of the form `data/YYYY-MM-DD-UUID`, where `YYYY-MM-DD` is the year,
                month, and day of the current date, and `UUID` is the last 6 digits
                of a UUID4 value.
            provider: a valid cloud provider, each DAAC has a provider code for their cloud distributions
            access: access method, either `"https"` (default) or `"s3"`.
                When URLs are provided, their scheme takes precedence.
            credentials_endpoint: If provided, this will be used to get S3 credentials
            threads: Parallel number of threads to use to download the files;
                adjust as necessary, default = 8.
            show_progress: whether or not to display a progress bar. If not specified, defaults to `True` for interactive sessions
                (i.e., in a notebook or a python REPL session), otherwise `False`.
            pqdm_kwargs: Additional keyword arguments to pass to pqdm, a parallel processing library.
                See pqdm documentation for available options. Default is to use immediate exception behavior
                and the number of jobs specified by the `threads` parameter.
            force: Force a redownload. By default, existing files are not overwritten.

        Returns:
            List of downloaded files
        """
        if not granules:
            msg = "List of URLs or DataGranule instances expected"
            raise ValueError(msg)

        if local_path is None:
            today = datetime.datetime.now(tz=datetime.UTC).strftime("%Y-%m-%d")
            uuid = uuid4().hex[:6]
            local_path = Path.cwd() / "data" / f"{today}-{uuid}"

        if show_progress is None:
            show_progress = _is_interactive()

        pqdm_kwargs = {
            "exception_behaviour": "immediate",  # should be overridden by pqdm_kwargs if passed
            "n_jobs": threads,
            "disable": not show_progress,
            **(pqdm_kwargs or {}),
        }

        return self._get(
            granules,
            Path(local_path),
            provider,
            access=normalize_access(access),
            credentials_endpoint=credentials_endpoint,
            pqdm_kwargs=pqdm_kwargs,
            force=force,
        )

    @singledispatchmethod
    def _get(  # noqa: PLR0913
        self,
        granules: list[DataGranule] | list[str],
        local_path: Path,
        provider: str | None = None,
        *,
        access: CanonicalAccessType = "https",
        credentials_endpoint: str | None = None,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        force: bool = False,
    ) -> list[Path]:
        """Retrieves data granules from a remote storage system.

           By default, data are downloaded over HTTPS. Set `access="s3"` to
           download directly from S3.

        Parameters:
            granules: A list of granules (DataGranule) instances or a list of granule links (HTTP).
            local_path: Local directory to store the remote data granules
            provider: a valid cloud provider, each DAAC has a provider code for their cloud distributions
            access: access method, either `"https"` (default) or `"s3"`.
                When URLs are provided, their scheme takes precedence.
            pqdm_kwargs: Additional keyword arguments to pass to pqdm, a parallel processing library.
                See pqdm documentation for available options. Default is to use immediate exception behavior
                and the number of jobs specified by the `threads` parameter.
            force: Force a redownload. By default, an existing file is not overwritten.

        Returns:
            None
        """
        msg = f"Cannot _get {granules}"
        raise NotImplementedError(msg)

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception_type(Exception),
    )
    def _download_cloud_file(
        self,
        s3_fs: fsspec.AbstractFileSystem,
        file: str,
        local_path: Path,
        force: bool = False,  # noqa: FBT001, FBT002
    ) -> Path:
        file_name = local_path / Path(file).name
        if file_name.exists() and not force:
            return file_name  # Skip if already exists and not forcing re-download

        with _sibling_tempfile(file_name) as temp_name:
            s3_fs.get_file(file, str(temp_name))
        logger.info("Downloading: %s", file_name)
        return file_name

    @_get.register
    def _get_urls(  # noqa: PLR0913
        self,
        granules: list[str],
        local_path: Path,
        provider: str | None = None,
        *,
        access: CanonicalAccessType = "https",  # noqa: ARG002
        credentials_endpoint: str | None = None,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        force: bool = False,
    ) -> list[Path]:
        data_links = granules
        s3_fs = s3fs.S3FileSystem()
        if (
            provider is None
            and credentials_endpoint is None
            and data_links[0].startswith("s3")
            and "cumulus" in data_links[0]
        ):
            msg = (
                "earthaccess can't yet guess the provider for cloud collections, "
                "we need to use one from `earthaccess.list_cloud_providers()` or if known the S3 credential endpoint"
            )
            raise ValueError(msg)
        if data_links[0].startswith("s3"):
            if credentials_endpoint is not None:
                logger.info(
                    "Accessing cloud dataset using credentials_endpoint: %s",
                    credentials_endpoint,
                )
                s3_fs = self.get_s3_filesystem(endpoint=credentials_endpoint)
            elif provider is not None:
                logger.info("Accessing cloud dataset using provider: %s", provider)
                s3_fs = self.get_s3_filesystem(provider=provider)

            def _download(file: str) -> Path | None:
                return self._download_cloud_file(s3_fs, file, local_path, force=force)

            try:
                results = pqdm(data_links, _download, **(pqdm_kwargs or {}))
            except Exception as e:
                msg = (
                    "An exception occurred while trying to access remote files on S3. "
                    "Check that S3 access is available for the requested granules. "
                    f"{_S3_ACCESS_HINT} "
                    f"Exception: {traceback.format_exc()}"
                )
                raise RuntimeError(msg) from e
            return [r for r in results if r is not None]

        return self._download_https_granules(
            data_links,
            local_path,
            pqdm_kwargs=pqdm_kwargs,
            force=force,
        )

    @_get.register
    def _get_granules(  # noqa: PLR0913
        self,
        granules: list[DataGranule],
        local_path: Path,
        provider: str | None = None,
        *,
        access: CanonicalAccessType = "https",
        credentials_endpoint: str | None = None,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        force: bool = False,
    ) -> list[Path]:
        _raise_for_missing_links(granules, access)

        provider = granules[0]["meta"]["provider-id"]
        data_links = list(
            chain.from_iterable(
                granule.data_links(access=access) for granule in granules
            ),
        )
        if not data_links:
            msg = "No data links found for the requested granules."
            raise ValueError(msg)

        total_size = round(sum(granule._size for granule in granules) / 1024, 2)  # noqa: SLF001
        logger.info(
            "Getting %s granules, approx download size: %s GB",
            len(granules),
            total_size,
        )

        if access == "s3":
            raise_for_mixed_providers(granules, "with access='s3'")
            endpoint = credentials_endpoint or self._own_s3_credentials(
                granules[0]["umm"]["RelatedUrls"],
            )
            if endpoint is not None:
                logger.info(
                    "Accessing cloud dataset using dataset endpoint credentials: %s",
                    endpoint,
                )
                s3_fs = self.get_s3_filesystem(endpoint=endpoint)
            else:
                logger.info("Accessing cloud dataset using provider: %s", provider)
                s3_fs = self.get_s3_filesystem(provider=provider)

            local_path.mkdir(parents=True, exist_ok=True)

            def _download(file: str) -> Path | None:
                return self._download_cloud_file(s3_fs, file, local_path, force=force)

            try:
                results = pqdm(data_links, _download, **(pqdm_kwargs or {}))
            except Exception as e:
                msg = (
                    "An exception occurred while trying to access remote files on S3. "
                    "Check that S3 access is available for the requested granules. "
                    f"{_S3_ACCESS_HINT} "
                    f"Exception: {traceback.format_exc()}"
                )
                raise RuntimeError(msg) from e
            return [r for r in results if r is not None]

        return self._download_https_granules(
            data_links,
            local_path,
            pqdm_kwargs=pqdm_kwargs,
            force=force,
        )

    def _clone_session_in_local_thread(
        self,
        original_session: requests.Session,
    ) -> None:
        """Clone the original session and store it in the local thread context.

        This method creates a new session that replicates the headers, cookies, and authentication settings
        from the provided original session. The new session is stored in a thread-local storage.

        Parameters:
            original_session (SessionWithHeaderRedirection): The session to be cloned.

        Returns:
            None
        """
        if not hasattr(self.thread_locals, "local_thread_session"):
            local_thread_session = self.auth.get_session()
            local_thread_session.headers.update(original_session.headers)
            local_thread_session.cookies.update(original_session.cookies)
            local_thread_session.auth = original_session.auth
            self.thread_locals.local_thread_session = local_thread_session

    @retry(
        reraise=True,
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        retry=retry_if_exception_type(Exception),
    )
    def _download_file(self, url: str, directory: Path, force: bool = False) -> Path:  # noqa: FBT001, FBT002
        """Download a single file using a bearer token.

        Parameters:
            url: the granule url
            directory: local directory
            force: Force a redownload. By default, existing files are not overwritten.

        Returns:
            A local filepath or an exception.
        """
        # If the get data link is an Opendap location
        if "opendap" in url and url.endswith(".html"):
            url = url.replace(".html", "")
        local_filename = url.split("/")[-1]
        path = directory / Path(local_filename)
        if not path.exists() or force:
            original_session = self.get_requests_session()
            # This reuses the auth cookie, we make sure we only authenticate N threads instead
            # of one per file, see #913
            self._clone_session_in_local_thread(original_session)
            session = self.thread_locals.local_thread_session
            with session.get(url, stream=True, allow_redirects=True) as r:
                if r.status_code in _HTTP_NO_AUTH_CODES:
                    text = (r.text or "").lower()
                    if "eula" in text:
                        msg = f"Eula Acceptance Failure for {url}"
                        raise EulaNotAccepted(msg)
                if not r.ok:
                    msg = f"Download failed for {url}. Status code: {r.status_code}"
                    raise DownloadFailure(msg)

                with (
                    _sibling_tempfile(path) as temp_path,
                    temp_path.open("wb") as f,
                ):
                    # Cap memory usage for large files at 1MB per write to disk per thread
                    # https://docs.python-requests.org/en/latest/user/quickstart/#raw-response-content
                    f.writelines(r.iter_content(chunk_size=1024 * 1024))
        else:
            logger.info("File %s already downloaded", local_filename)
        return path

    def _download_https_granules(
        self,
        urls: list[str],
        directory: Path,
        *,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        force: bool = False,
    ) -> list[Any]:
        """Downloads a list of URLS into the data directory.

        Parameters:
            urls: list of granule URLs from an HTTPS distribution URL
            directory: local directory to store the downloaded files
            pqdm_kwargs: Additional keyword arguments to pass to pqdm, a parallel processing library.
                See pqdm documentation for available options. Default is to use immediate exception behavior
                and the number of jobs specified by the `threads` parameter.
            force: Force redownload. By default, existing files are not overwritten.

        Returns:
            A list of local filepaths to which the files were downloaded.
        """
        if urls is None:
            msg = "The granules didn't provide a valid GET DATA link"
            raise ValueError(msg)
        if self.auth is None:
            msg = (
                "We need to be logged into NASA EDL in order to download data granules"
            )
            raise ValueError(msg)
        directory.mkdir(parents=True, exist_ok=True)

        arguments = [(url, directory, force) for url in urls]

        pqdm_kwargs = {
            "exception_behaviour": "immediate",
            "disable": True,
            **(pqdm_kwargs or {}),
            # We don't want a user to be able to override the following kwargs,
            # which is why they appear *after* spreading pqdm_kwargs above.
            "argument_type": "args",
        }

        return pqdm(arguments, self._download_file, **pqdm_kwargs)

    def _open_urls_https(
        self,
        url_mapping: Mapping[str, DataGranule | None],
        *,
        pqdm_kwargs: Mapping[str, Any] | None = None,
        open_kwargs: dict[str, Any] | None = None,
    ) -> list[fsspec.AbstractFileSystem]:
        https_fs = self.get_fsspec_session()

        try:
            return _open_files(
                url_mapping,
                https_fs,
                pqdm_kwargs=pqdm_kwargs,
                open_kwargs=open_kwargs,
            )
        except Exception:
            logger.exception(
                "An exception occurred while trying to access remote files via HTTPS",
            )
            raise
