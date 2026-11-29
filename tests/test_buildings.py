from collections import Counter
from unittest import TestCase

import numpy as np
from shapely.geometry import box

from buildings import Building, building_height, prepare_buildings
from map_data import BUILDINGS, Frame
from relief_mesh import edges, height_levels, make_grid, make_meshes


class BuildingTests(TestCase):
    def test_height_tags_and_estimate(self):
        self.assertEqual(building_height({"height": "12 m", "building:levels": "2"}), 12)
        self.assertAlmostEqual(building_height({"height": "25 ft"}), 7.62)
        self.assertEqual(building_height({"building:levels": "3"}), 9)
        self.assertEqual(building_height({}), 7)

    def test_touching_buildings_share_one_printable_shell(self):
        frame = Frame(40, -74, 20, 20, 0.4)
        ways = []
        for index, polygon in enumerate((box(3, 3, 6, 6), box(6, 6, 9, 9))):
            geometry = [dict(zip(("lat", "lon"), frame.to_geo(x, y))) for x, y in polygon.exterior.coords]
            ways.append({"type": "way", "id": index, "tags": {"building": "yes"}, "geometry": geometry})

        footprints = prepare_buildings(frame, ways, box(0, 0, 20, 20), None, 0.75)

        self.assertEqual(len(footprints), 1)
        self.assertGreater(footprints[0].footprint.area, 17.99)

    def test_building_clears_the_cut_edge(self):
        frame = Frame(40, -74, 20, 20, 0.4)
        outline = box(0, 0, 20, 20)
        geometry = [dict(zip(("lat", "lon"), frame.to_geo(x, y))) for x, y in box(18, 3, 22, 6).exterior.coords]
        way = {"type": "way", "id": 1, "tags": {"building": "yes"}, "geometry": geometry}

        building, = prepare_buildings(frame, [way], outline, None, 0.75)

        self.assertAlmostEqual(building.footprint.distance(outline.boundary), 0.02)

    def test_building_refines_adjacent_cells_and_has_a_flat_roof(self):
        building = Building(box(3.123, 4.55, 6.01, 10.8), 1.2)
        raster = np.zeros((81, 81), dtype=np.uint8)
        raster[:, 16:20] = 2
        points, cells, center = make_grid(20, 20, "rectangle", 0.75, raster, 4, buildings=[building])
        meshes, _ = make_meshes(points, cells, center)
        terrain = np.array([y for _, y in points])
        levels = height_levels(terrain, 4, 24, True, cells, [building])

        for mesh in meshes.values():
            sides = Counter(side for face in mesh.triangles for side in edges(face))
            self.assertTrue(all(n == 1 and sides[b, a] == 1 for (a, b), n in sides.items()))
        roof_vertices = [point for level, point in meshes[BUILDINGS].vertices if level == 4]
        self.assertGreater(len(roof_vertices), 0)
        self.assertAlmostEqual(float(np.ptp(levels[4, roof_vertices])), 0)
        self.assertAlmostEqual(levels[4, roof_vertices].max() - levels[2, roof_vertices].max(), 1.2)
        self.assertLessEqual(levels[4, roof_vertices].max(), 24)
