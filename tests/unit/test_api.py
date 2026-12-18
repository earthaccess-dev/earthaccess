from unittest.mock import MagicMock

import earthaccess
import pytest
from earthaccess.exceptions import LoginRequired

URLS = ["https://example.com/granule.nc"]


@pytest.mark.parametrize(
    "function",
    [
        pytest.param(
            lambda: earthaccess.open(URLS),
            id="open",
        ),
        pytest.param(
            lambda: earthaccess.download(URLS),
            id="download",
        ),
        pytest.param(
            earthaccess.get_fsspec_https_session,
            id="get_fsspec_https_session",
        ),
        pytest.param(
            earthaccess.get_requests_https_session,
            id="get_requests_https_session",
        ),
        pytest.param(
            lambda: earthaccess.get_s3_filesystem(daac="NSIDC"),
            id="get_s3_filesystem",
        ),
    ],
)
def test_raises_clear_error_without_login(monkeypatch, function):
    monkeypatch.setattr(earthaccess, "__store__", None, raising=False)

    with pytest.raises(LoginRequired, match=r"earthaccess\.login\(\)"):
        function()


@pytest.mark.parametrize(
    "function",
    [
        pytest.param(
            lambda: earthaccess.get_s3_credentials(daac="NSIDC"),
            id="get_s3_credentials",
        ),
        pytest.param(
            earthaccess.get_edl_token,
            id="get_edl_token",
        ),
    ],
)
def test_auth_functions_raise_clear_error_without_login(monkeypatch, function):
    monkeypatch.setattr(earthaccess, "__auth__", earthaccess.Auth(), raising=False)

    with pytest.raises(LoginRequired, match=r"earthaccess\.login\(\)"):
        function()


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


def test_login_rejects_unknown_strategy():
    with pytest.raises(ValueError, match="netcr"):
        earthaccess.login(strategy="netcr")
