import warnings
from unittest.mock import MagicMock

import earthaccess
import pytest
from earthaccess.search import DataCollectionsQuery, DataGranulesQuery

NO_SPATIAL = {"GranuleSpatialRepresentation": "NO_SPATIAL"}
CARTESIAN = {"GranuleSpatialRepresentation": "CARTESIAN"}
BBOX = (-180, -90, 180, 90)


@pytest.fixture
def mock_cmr(monkeypatch):
    """Fake CMR, and return the mock used to look up collections."""

    def _mock_cmr(*spatial_extents, hits=0):
        collections = [
            {"umm": {"ShortName": "TEMPO_IRR_L1", "SpatialExtent": extent}}
            for extent in spatial_extents
        ]
        get_collections = MagicMock(return_value=collections)
        monkeypatch.setattr(DataGranulesQuery, "hits", lambda _: hits)
        monkeypatch.setattr(DataGranulesQuery, "get_all", lambda _: [])
        monkeypatch.setattr(DataCollectionsQuery, "get", get_collections)
        return get_collections

    return _mock_cmr


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("bounding_box", BBOX),
        ("polygon", [(0, 0), (1, 0), (1, 1), (0, 0)]),
        ("point", (0, 0)),
        ("line", [(0, 0), (1, 1)]),
        ("circle", (0, 0, 1000)),
    ],
)
def test_warns_for_each_spatial_filter(mock_cmr, name, value):
    mock_cmr(NO_SPATIAL)

    with pytest.warns(UserWarning, match=f"TEMPO_IRR_L1.*without: {name}"):
        results = earthaccess.search_data(short_name="TEMPO_IRR_L1", **{name: value})

    assert len(results) == 0


@pytest.mark.parametrize(
    "spatial_extents",
    [
        pytest.param([CARTESIAN], id="spatial"),
        pytest.param([NO_SPATIAL, CARTESIAN], id="mixed"),
        pytest.param([None], id="missing-extent"),
        pytest.param([], id="unknown-collection"),
    ],
)
def test_does_not_warn_when_filter_may_not_be_the_cause(mock_cmr, spatial_extents):
    mock_cmr(*spatial_extents)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        earthaccess.search_data(short_name="TEMPO_IRR_L1", bounding_box=BBOX)


@pytest.mark.parametrize(
    ("hits", "kwargs"),
    [
        pytest.param(0, {}, id="no-spatial-filter"),
        pytest.param(5, {"bounding_box": BBOX}, id="granules-found"),
    ],
)
def test_does_not_look_up_collections_needlessly(mock_cmr, hits, kwargs):
    get_collections = mock_cmr(NO_SPATIAL, hits=hits)

    earthaccess.search_data(short_name="TEMPO_IRR_L1", **kwargs)

    get_collections.assert_not_called()


def test_failed_lookup_does_not_fail_the_search(mock_cmr):
    mock_cmr().side_effect = RuntimeError("CMR is down")

    results = earthaccess.search_data(short_name="TEMPO_IRR_L1", bounding_box=BBOX)

    assert len(results) == 0
