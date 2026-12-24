from earthaccess.search import DataGranulesQuery


def test_circle_spatial_query_requires_collection_parameter():
    query = DataGranulesQuery().circle(-105.6, 36.38, 1000.0)
    assert not query._valid_state()

    query_with_collection = (
        DataGranulesQuery().short_name("ATL06").circle(-105.6, 36.38, 1000.0)
    )
    assert query_with_collection._valid_state()
