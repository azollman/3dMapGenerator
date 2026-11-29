from collections import Counter
from unittest import TestCase

import numpy as np
from shapely.geometry import Polygon, box

from map_data import HOME
from relief_mesh import SKIN_MM, cross, edges, height_levels, make_grid, make_meshes, marker_polygon


class HomeMarkerTests(TestCase):
    def test_heart_and_subcell_dot_remain_flush_with_exact_outlines(self):
        for icon, size in (("heart", 6.5), ("dot", 0.65)):
            with self.subTest(icon=icon):
                self.check_inlay(icon, size)

    def check_inlay(self, icon, size):
        outline = box(0, 0, 20, 20)
        inlay = Polygon(marker_polygon((10.13, 10.17), size, outline, icon))
        raster = np.zeros((81, 81), dtype=np.uint8)
        raster[:, 34:37] = 2
        points, cells, center = make_grid(20, 20, "rectangle", 0.75, raster, 4, inlay=inlay)
        meshes, _ = make_meshes(points, cells, center)
        elevations = np.array([y for _, y in points])
        levels = height_levels(elevations, 4, 24, False, cells)

        self.assertAlmostEqual(inlay.bounds[3] - inlay.bounds[1], size)
        home = meshes[HOME]
        top_area = 0
        for a, b, c in home.triangles:
            vertices = [home.vertices[i] for i in (a, b, c)]
            if all(level == 3 for level, _ in vertices):
                top_area += cross(*(points[i] for _, i in vertices)) / 2
        self.assertAlmostEqual(top_area, inlay.area, places=5)
        for level, point in home.vertices:
            if level == 3:
                self.assertEqual(levels[3, point], levels[2, point])
                self.assertAlmostEqual(levels[3, point] - levels[1, point], SKIN_MM)
        for mesh in meshes.values():
            directed = Counter(side for face in mesh.triangles for side in edges(face))
            self.assertTrue(all(n == 1 and directed[b, a] == 1 for (a, b), n in directed.items()))
