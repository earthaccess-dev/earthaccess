from unittest.mock import MagicMock

import earthaccess
import pytest

URLS = ["https://example.com/granule.nc"]

NEEDS_LOGIN = {
    "open": lambda: earthaccess.open(URLS),
    "download": lambda: earthaccess.download(URLS),
    "get_fsspec_https_session": earthaccess.get_fsspec_https_session,
    "get_requests_https_session": earthaccess.get_requests_https_session,
    "get_s3_filesystem": lambda: earthaccess.get_s3_filesystem(daac="NSIDC"),
}


@pytest.mark.parametrize("function_name", NEEDS_LOGIN)
def test_raises_clear_error_without_login(monkeypatch, function_name):
    monkeypatch.setattr(earthaccess, "__store__", None, raising=False)

    with pytest.raises(RuntimeError, match=r"earthaccess\.login\(\)"):
        NEEDS_LOGIN[function_name]()


def test_get_s3_filesystem_checks_arguments_before_login(monkeypatch):
    monkeypatch.setattr(earthaccess, "__store__", None, raising=False)

    with pytest.raises(ValueError, match="Invalid set of input arguments"):
        earthaccess.get_s3_filesystem()


def test_download_uses_store_after_login(monkeypatch, tmp_path):
    store = MagicMock()
    store.get.return_value = [tmp_path / "granule.nc"]
    monkeypatch.setattr(earthaccess, "__store__", store, raising=False)

    assert earthaccess.download(URLS, tmp_path) == [tmp_path / "granule.nc"]
    store.get.assert_called_once()


def test_get_fsspec_https_session_uses_store_after_login(monkeypatch):
    store = MagicMock()
    monkeypatch.setattr(earthaccess, "__store__", store, raising=False)

    assert earthaccess.get_fsspec_https_session() is store.get_fsspec_session()
