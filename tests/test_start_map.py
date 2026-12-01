from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from shapely.geometry import Point, box

import start_map


class StarterTests(TestCase):
    def test_boundary_joins_way_fragments_and_preserves_holes(self):
        def member(role, points):
            return {"type": "way", "role": role, "geometry": [{"lon": x, "lat": y} for x, y in points]}

        element = {"type": "relation", "members": [
            member("outer", [(0, 0), (4, 0), (4, 4)]),
            member("outer", [(0, 0), (0, 4), (4, 4)]),
            member("inner", [(1, 1), (2, 1), (2, 2), (1, 2), (1, 1)]),
            member("outer", [(6, 0), (7, 0), (7, 1), (6, 1), (6, 0)]),
        ]}

        boundary = start_map.boundary_geometry(element)

        self.assertEqual(boundary.geom_type, "MultiPolygon")
        self.assertAlmostEqual(boundary.area, 16)
        self.assertFalse(boundary.covers(Point(1.5, 1.5)))
        self.assertTrue(boundary.covers(Point(6.5, 0.5)))

    def test_place_search_prefers_named_settlement_over_unrelated_results(self):
        def feature(name, key, identifier):
            return {"properties": {"name": name, "osm_key": key, "osm_type": "R", "osm_id": identifier},
                    "geometry": {"coordinates": [0, 0]}}

        result = [feature("Maple Heights", "landuse", 2), feature("Maplewood", "place", 3), feature("Maple Town", "place", 4)]
        with TemporaryDirectory() as directory, patch.object(start_map, "photon_search", return_value=result) as search:
            cache = Path(directory)
            selected = start_map.choose_municipality("Maple, Test State", cache)
            cached = start_map.choose_municipality("Maple, Test State", cache)

        self.assertEqual(selected["osm_id"], 4)
        self.assertEqual(selected, cached)
        search.assert_called_once()

    def test_address_requires_an_exact_match_inside_the_boundary(self):
        def feature(number, x, y):
            return {"properties": {"housenumber": number, "street": "Maple Avenue"},
                    "geometry": {"coordinates": [x, y]}}

        place = {"name": "Test Town", "state": "Test State", "countrycode": "US"}
        results = [feature("12", 5, 1), feature("21", 1, 1), feature("12", 2, 3)]
        with patch.object(start_map, "photon_search", return_value=results):
            point, source = start_map.match_address("12 Maple Ave", place, box(0, 0, 4, 4))

        self.assertEqual(point, (3, 2))
        self.assertEqual(source, "OpenStreetMap")

    def test_optional_address_becomes_a_dot_in_the_exporter(self):
        place = {"name": "Test Town", "state": "Test State", "osm_id": 1}
        with (patch.object(start_map, "choose_municipality", return_value=place),
              patch.object(start_map, "municipality_boundary", return_value=(Path("boundary.geojson"), box(0, 0, 4, 4))),
              patch.object(start_map, "match_address", return_value=((2, 3), "OpenStreetMap")),
              patch.object(start_map, "export_map", return_value=0) as export):
            status = start_map.main(["Test Town", "--address", "12 Maple Ave", "--no-buildings"])

        arguments, = export.call_args.args
        self.assertEqual(status, 0)
        self.assertIn("--no-buildings", arguments)
        self.assertIn("--home=2.00000000,3.00000000", arguments)
        self.assertEqual(arguments[arguments.index("--home-icon") + 1], "dot")
        self.assertNotIn("12 Maple Ave", " ".join(arguments))

    def test_census_accepts_an_omitted_direction_and_rejects_a_conflict(self):
        match = {"matchedAddress": "12 W Maple Ave, Test Town, TS", "addressComponents": {"preDirection": "W"}}
        keys = start_map.census_address_keys(match)

        self.assertIn(start_map.address_key("12 Maple Avenue"), keys)
        self.assertNotIn(start_map.address_key("12 E Maple Avenue"), keys)
        self.assertNotIn(start_map.address_key("21 Maple Avenue"), keys)
