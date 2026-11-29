from collections import Counter
from unittest import TestCase

import numpy as np
from shapely import union_all
from shapely.geometry import MultiPolygon, Polygon, box

from municipal import fit_boundary
from relief_mesh import edges, make_grid, make_meshes, marker_polygon


class MunicipalMeshTests(TestCase):
    def test_fit_preserves_proportions(self):
        frame, footprint = fit_boundary(box(-74.28, 40.73, -74.23, 40.76), 200, 80)

        self.assertLess(frame.width, 200)
        self.assertAlmostEqual(frame.depth, 80)
        self.assertAlmostEqual(frame.mm_per_latitude * 0.03, frame.depth)
        self.assertAlmostEqual(frame.mm_per_longitude * 0.05, frame.width)
        for actual, expected in zip(footprint.bounds, (0, 0, frame.width, frame.depth)):
            self.assertAlmostEqual(actual, expected)

    def test_base_follows_concavity_hole_and_separate_island(self):
        main = Polygon([(0, 0), (20, 0), (20, 6), (7, 6), (7, 20), (0, 20)],
                       holes=[[(2, 2), (4, 2), (4, 4), (2, 4)]])
        footprint = MultiPolygon([main, box(15, 14, 20, 20)])
        raster = np.zeros((81, 81), dtype=np.uint8)
        raster[:, 11:17] = 2
        raster[55:65, :] = 1
        points, cells, center = make_grid(20, 20, "municipal", 0.91, raster, 4, footprint)
        meshes, _ = make_meshes(points, cells, center)

        for mesh in meshes.values():
            sides = Counter(side for face in mesh.triangles for side in edges(face))
            self.assertTrue(all(count == 1 and sides[b, a] == 1 for (a, b), count in sides.items()))
        base = meshes[0]
        bottom = []
        for face in base.triangles:
            vertices = [base.vertices[index] for index in face]
            if all(level == 0 for level, _ in vertices):
                bottom.append(Polygon([points[point] for _, point in vertices]))
        self.assertLess(union_all(bottom).symmetric_difference(footprint).area, 0.0001)

    def test_home_must_fit_inside_boundary(self):
        footprint = Polygon(box(0, 0, 20, 20).exterior.coords, holes=[box(9, 8, 12, 12).exterior.coords])

        self.assertEqual(len(marker_polygon((5, 5), 4, footprint)), 7)
        with self.assertRaisesRegex(ValueError, "fit entirely inside"):
            marker_polygon((8, 10), 4, footprint)
