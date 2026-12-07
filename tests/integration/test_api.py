import logging
import operator as op
import os
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import earthaccess
import pytest
import responses
from earthaccess.exceptions import LoginRequired, ServiceOutage
from earthaccess.system import PROD, UAT

logger = logging.getLogger(__name__)


dataset_valid_params = [
    {"data_center": "NSIDC", "cloud_hosted": True},
    {"keyword": "aerosol", "cloud_hosted": False},
    {"daac": "NSIDC", "keyword": "ocean", "cloud_hosted": True},
]

granules_valid_params = [
    {
        "data_center": "NSIDC",
        "short_name": "ATL08",
        "cloud_hosted": True,
        # Chiapas, Mexico
        "bounding_box": (-92.86, 16.26, -91.58, 16.97),
    },
    {
        "concept_id": "C2021957295-LPCLOUD",
        "day_night_flag": "day",
        "cloud_cover": (0, 20),
        # Southern Ireland
        "bounding_box": (-10.15, 51.61, -7.59, 52.43),
    },
]

services = ("Earthdata Login", "Common Metadata Repository")
expected = dict.fromkeys(services, "Unknown")

nasa_statuses = {
    PROD: {
        "success": True,
        "statuses": [
            {"name": "MMT (SIT)", "status": "OK"},
            {"name": "Status App Test Application", "status": "OK"},
            {"name": "NSIDC DAAC OpenAltimetry", "status": "OK"},
            {"name": "ED Pub", "status": "OK"},
            {"name": "Earthdata Login", "status": "OK"},
            {"name": "Common Metadata Repository (PROD)", "status": "OK"},
        ],
    },
    UAT: {
        "success": True,
        "statuses": [
            {"name": "MMT (SIT)", "status": "OK"},
            {"name": "Status App Test Application", "status": "OK"},
            {"name": "NSIDC DAAC OpenAltimetry", "status": "OK"},
            {"name": "ED Pub", "status": "OK"},
            {"name": "Earthdata Login (UAT)", "status": "OK"},
            {"name": "Common Metadata Repository", "status": "OK"},
        ],
    },
}


@pytest.mark.parametrize(
    ("system", "nasa_response", "expected"),
    [
        (
            PROD,
            nasa_statuses[PROD],
            {"Earthdata Login": "OK", "Common Metadata Repository": "OK"},
        ),
        (
            UAT,
            nasa_statuses[UAT],
            {"Earthdata Login": "OK", "Common Metadata Repository": "OK"},
        ),
    ],
)
@responses.activate
def test_earthdata_status_happy_path(system, nasa_response, expected):
    responses.add(
        responses.GET,
        system.status_api_url,
        json=nasa_response,
        status=200,
    )

    result = earthaccess.status(system)
    assert isinstance(result, dict)
    assert result == expected


@responses.activate
def test_earthdata_status_service_outage():
    responses.add(
        responses.GET,
        "https://status.earthdata.nasa.gov/api/v1/statuses",
        json={
            "statuses": [
                {"name": "Earthdata Login", "status": "Degraded"},
                {"name": "Common Metadata Repository", "status": "OK"},
            ],
        },
        status=200,
    )
    with pytest.raises(ServiceOutage):
        earthaccess.status(raise_on_outage=True)


@responses.activate
def test_earthdata_status_malformed_json():
    responses.add(
        responses.GET,
        "https://status.earthdata.nasa.gov/api/v1/statuses",
        body='{"x": 5,}',
        status=200,
    )

    result = earthaccess.status()
    assert isinstance(result, dict)
    assert result == expected


@responses.activate
def test_earthdata_status_fetch_fail():
    responses.add(
        responses.GET,
        "https://status.earthdata.nasa.gov/api/v1/statuses",
        body="Internal Server Error",
        status=500,
    )

    result = earthaccess.status()
    assert isinstance(result, dict)
    assert result == expected


def test_auth_returns_valid_auth_class():
    auth = earthaccess.login(strategy="environment")
    assert isinstance(auth, earthaccess.Auth)
    assert isinstance(earthaccess.__auth__, earthaccess.Auth)
    assert earthaccess.__auth__.authenticated


def test_dataset_search_returns_none_with_no_parameters():
    results = earthaccess.search_datasets()
    assert isinstance(results, earthaccess.CollectionResults)
    assert len(results) == 0


@pytest.mark.parametrize("kwargs", dataset_valid_params)
def test_dataset_search_returns_valid_results(kwargs):
    results = earthaccess.search_datasets(**kwargs)
    assert isinstance(results, earthaccess.CollectionResults)
    assert isinstance(results[0], dict)


def test_dataset_search_summary_missing_file_dist_info():
    results = earthaccess.search_datasets(short_name="AIRS_CPR_IND", daac="GES_DISC")
    collection_with_no_file_distribution_information = results[0]
    assert collection_with_no_file_distribution_information.summary["file-type"] == ""


@pytest.mark.parametrize("kwargs", granules_valid_params)
def test_granules_search_returns_valid_results(kwargs):
    results = earthaccess.search_data(count=10, **kwargs)
    assert isinstance(results, earthaccess.GranuleResults)
    assert len(results) <= 10


@pytest.mark.parametrize("selection", [0, slice(None)])
@pytest.mark.parametrize("use_url", [True, False])
def test_download(tmp_path, selection, use_url, access):
    earthaccess.login(strategy="environment")
    results = earthaccess.search_data(
        count=2,
        short_name="ATL08",
        cloud_hosted=True,
        bounding_box=(-92.86, 16.26, -91.58, 16.97),
    )
    provider = results[0]["meta"]["provider-id"]
    if use_url:
        # Download via file URL string instead of DataGranule object
        results = [link for r in results for link in r.data_links(access=access)]
    result = results[selection]
    files = earthaccess.download(
        result,
        str(tmp_path),
        provider=provider,
        access=access,
    )
    assert isinstance(files, list)
    assert files
    assert all(Path(f).exists() for f in files)


@pytest.mark.parametrize("selection", [0, slice(None)])
@pytest.mark.parametrize("use_url", [True, False])
def test_open(selection, use_url, access):
    earthaccess.login(strategy="environment")
    granules = earthaccess.search_data(
        count=2,
        short_name="ATL08",
        cloud_hosted=True,
        bounding_box=(-92.86, 16.26, -91.58, 16.97),
    )
    provider = granules[0]["meta"]["provider-id"]
    if use_url:
        results = [link for r in granules for link in r.data_links(access=access)]
    else:
        results = granules
    selected = results[selection]
    if not isinstance(selected, list):
        selected = [selected]
    files = earthaccess.open(selected, provider=provider, access=access)
    assert isinstance(files, list)
    assert files
    for file in files:
        assert not isinstance(file, Exception)
        assert file.read(16)
        file.close()


@pytest.mark.parametrize(
    ("force", "cmp"),
    [
        # Redownloading should update all of the mtimes, so first list of mtimes will be less than second list of mtimes
        (True, op.lt),
        # No forced downloading, so first list of mtimes will be the same as the second list of mtimes
        (False, op.eq),
    ],
)
def test_force_download(
    tmp_path,
    force: bool,
    cmp: Callable[[float, float], bool],
    access,
):
    results = earthaccess.search_data(
        count=2,
        short_name="ATL08",
        cloud_hosted=True,
        bounding_box=(-92.86, 16.26, -91.58, 16.97),
    )
    files = earthaccess.download(results, str(tmp_path), force=force, access=access)
    assert isinstance(files, list)
    assert all(Path(f).exists() for f in files)

    # Make sure no temp files are left behind
    assert len(list(tmp_path.iterdir())) == len(files)

    # Verify force behavior by calling download again and checking mtimes
    first_mtimes = [f.stat().st_mtime for f in files]
    second_files = earthaccess.download(
        results, str(tmp_path), force=force, access=access
    )
    second_mtimes = [f.stat().st_mtime for f in second_files]
    assert all(
        cmp(*mtime_pair)
        for mtime_pair in zip(first_mtimes, second_mtimes, strict=False)
    )


def fail_to_download_file(*args, **kwargs):  # noqa: ARG001
    msg = "Download failed"
    raise OSError(msg)


def test_download_immediate_failure(tmp_path: Path):
    results = earthaccess.search_data(
        short_name="ATL06",
        bounding_box=(-10, 20, 10, 50),
        temporal=("1999-02", "2019-03"),
        count=3,
    )

    with (
        patch.object(earthaccess.__store__, "_download_file", fail_to_download_file),
        pytest.raises(IOError, match="Download failed"),
    ):
        # By default, we set pqdm exception_behavior to "immediate" so that
        # it simply propagates the first download error it encounters, halting
        # any further downloads.
        earthaccess.download(results, tmp_path, pqdm_kwargs={"disable": True})


def test_download_deferred_failure(tmp_path: Path):
    count = 3
    results = earthaccess.search_data(
        short_name="ATL06",
        bounding_box=(-10, 20, 10, 50),
        temporal=("1999-02", "2019-03"),
        count=count,
    )

    with (
        patch.object(earthaccess.__store__, "_download_file", fail_to_download_file),
        # With "deferred" exceptions, pqdm catches all exceptions, then at the end
        # raises a single generic Exception, passing the sequence of caught exceptions
        # as arguments to the Exception constructor.
        pytest.raises(Exception) as exc_info,  # noqa: PT011
    ):
        earthaccess.download(
            results,
            tmp_path,
            pqdm_kwargs={"exception_behaviour": "deferred", "disable": True},
        )

    errors = exc_info.value.args
    assert len(errors) == count
    assert all(isinstance(e, IOError) and str(e) == "Download failed" for e in errors)


def test_auth_environ(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("EARTHDATA_TOKEN", raising=False)
    earthaccess.login(strategy="environment")
    environ = earthaccess.auth_environ()
    assert environ == {
        "EARTHDATA_USERNAME": os.environ["EARTHDATA_USERNAME"],
        "EARTHDATA_PASSWORD": os.environ["EARTHDATA_PASSWORD"],
    }


def test_auth_environ_raises(monkeypatch):
    # Ensure `earthaccess.__auth__` always returns a new,
    # unauthenticated `earthaccess.Auth` instance, bypassing
    # automatic auth behavior
    monkeypatch.setattr(earthaccess, "__auth__", earthaccess.Auth())

    # Ensure `earthaccess.auth_environ()` raises an informative error
    # when not authenticated
    with pytest.raises(LoginRequired, match="authenticate"):
        earthaccess.auth_environ()
