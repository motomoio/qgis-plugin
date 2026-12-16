# SPDX-License-Identifier: GPL-2.0-or-later
import pytest

from motomo.core.geometry import geojson_to_wkt


def test_polygon_wordt_een_multipolygon():
    geo = {
        "type": "Polygon",
        "coordinates": [
            [[5, 52], [5.5, 52], [5.5, 52.5], [5, 52]],
            [[5.1, 52.1], [5.2, 52.1], [5.1, 52.2], [5.1, 52.1]],
        ],
    }
    assert geojson_to_wkt(geo) == ("MULTIPOLYGON(((5 52,5.5 52,5.5 52.5,5 52),(5.1 52.1,5.2 52.1,5.1 52.2,5.1 52.1)))")


def test_multipolygon_blijft_een_multipolygon():
    geo = {
        "type": "MultiPolygon",
        "coordinates": [[[[1, 1], [2, 1], [2, 2], [1, 1]]], [[[3, 3], [4, 3], [4, 4], [3, 3]]]],
    }
    assert geojson_to_wkt(geo) == "MULTIPOLYGON(((1 1,2 1,2 2,1 1)),((3 3,4 3,4 4,3 3)))"


@pytest.mark.parametrize(
    "geo",
    [
        None,
        "tekst",
        {},
        {"type": "Point", "coordinates": [1, 2]},
        {"type": "Polygon"},
        {"type": "Polygon", "coordinates": []},
        {"type": "Polygon", "coordinates": [[["a", 1]]]},
        {"type": "MultiPolygon", "coordinates": [[]]},
    ],
)
def test_onbruikbare_geometrie_is_none(geo):
    assert geojson_to_wkt(geo) is None
