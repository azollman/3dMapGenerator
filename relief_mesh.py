"""Build registered, watertight material meshes from a hexagonal sampling grid."""

from collections import Counter
from math import cos, pi, sin, sqrt

import numpy as np
from shapely import constrained_delaunay_triangles, difference, intersection, prepare, set_precision, union_all
from shapely.geometry import Polygon
from shapely.strtree import STRtree

from map_data import BUILDINGS, HOME


HEX_CORNERS = ((2, 0), (1, 1), (-1, 1), (-2, 0), (-1, -1), (1, -1))
SKIN_MM = 0.8
MARKER_RISE_MM = 1.2
MESH_PRECISION_MM = 0.000001
POINT_NEIGHBORS = tuple((x * MESH_PRECISION_MM, y * MESH_PRECISION_MM)
                        for x in (-1, 0, 1) for y in (-1, 0, 1) if x or y)


def outline(width, depth, shape):
    if shape == "rectangle":
        return [(0, 0), (width, 0), (width, depth), (0, depth)]
    if shape == "hexagon":
        return [(width * x, depth * y) for x, y in ((1, .5), (.75, 1), (.25, 1), (0, .5), (.25, 0), (.75, 0))]
    return [((1 + cos(i * pi / 48)) * width / 2, (1 + sin(i * pi / 48)) * depth / 2) for i in range(96)]


def edges(polygon):
    return zip(polygon, (*polygon[1:], polygon[0]))


def cross(a, b, point):
    return (b[0] - a[0]) * (point[1] - a[1]) - (b[1] - a[1]) * (point[0] - a[0])


def clip_cell(cell, bounds):
    for a, b in bounds:
        clipped = []
        for start, end in edges(cell):
            start_side, end_side = cross(a, b, start), cross(a, b, end)
            if (start_side < 0) != (end_side < 0):
                fraction = start_side / (start_side - end_side)
                clipped.append(tuple(s + fraction * (e - s) for s, e in zip(start, end)))
            if end_side >= 0:
                clipped.append(end)
        if len(clipped) < 3:
            return []
        cell = clipped
    return cell


def marker_polygon(center, size, footprint, icon="house"):
    x, y = center
    if icon == "dot":
        radius = size / 2
        angles = [i * pi / 16 for i in range(32)]
        polygon = [(x + radius * cos(t), y + radius * sin(t)) for t in angles]
    elif icon == "heart":
        angles = [i * pi / 32 for i in range(64)]
        curve = [(16 * sin(t) ** 3, 13 * cos(t) - 5 * cos(2 * t) - 2 * cos(3 * t) - cos(4 * t)) for t in angles]
        bottom, top = min(dy for _, dy in curve), max(dy for _, dy in curve)
        scale = size / (top - bottom)
        polygon = [(x + dx * scale, y + (dy - (top + bottom) / 2) * scale) for dx, dy in curve]
    else:
        house = ((-.41, -.5), (.41, -.5), (.41, .04), (.54, .04),
                 (0, .5), (-.54, .04), (-.41, .04))
        polygon = [(x + dx * size, y + dy * size) for dx, dy in house]
    if not footprint.contains_properly(Polygon(polygon)):
        raise ValueError("The home icon must fit entirely inside the footprint. Pick an interior point or reduce --home-size-mm.")
    return polygon


def hexagons(width, depth, pitch):
    step_x, step_y = pitch / (2 * sqrt(3)), pitch / 2
    number_cols = int(width / (step_x * 3)) + 2
    number_rows = int(depth / pitch) + 2
    for col in range(-1, number_cols):
        cx = 3 * col
        for row in range(-1, number_rows):
            cy = 2 * row + col % 2
            yield cx * step_x, cy * step_y, [((cx + dx) * step_x, (cy + dy) * step_y) for dx, dy in HEX_CORNERS]


def convex_cells(width, depth, shape, pitch):
    bounds = list(edges(outline(width, depth, shape)))
    safe_radius = cos(pi / 96) - 2 * pitch / min(width, depth)
    for x, y, cell in hexagons(width, depth, pitch):
        if shape == "ellipse":
            radius = ((2 * x / width - 1) ** 2 + (2 * y / depth - 1) ** 2) ** .5
            if radius > 1 + 2 * pitch / min(width, depth):
                continue
            inside = radius < safe_radius
        elif shape == "rectangle":
            inside = pitch / sqrt(3) <= x <= width - pitch / sqrt(3) and pitch / 2 <= y <= depth - pitch / 2
        else:
            inside = all(cross(a, b, point) >= 0 for a, b in bounds for point in cell)
        if not inside:
            cell = clip_cell(cell, bounds)
            if not cell:
                continue
            x = sum(point[0] for point in cell) / len(cell)
            y = sum(point[1] for point in cell) / len(cell)
        yield x, y, cell


def mesh_point(point):
    return tuple(round(value, 6) for value in point)


def polygon_parts(geometry):
    if isinstance(geometry, Polygon):
        if not geometry.is_empty:
            yield geometry
    elif hasattr(geometry, "geoms"):
        for piece in geometry.geoms:
            yield from polygon_parts(piece)


def clipped_triangles(geometry):
    for piece in polygon_parts(geometry):
        for triangle in constrained_delaunay_triangles(piece).geoms:
            vertices = list(triangle.exterior.coords)[:-1]
            if cross(*vertices) < 0:
                vertices.reverse()
            yield vertices


def municipal_cells(width, depth, pitch, footprint):
    # Snap both operands to the same precision so neighboring cells share
    # identical intersection vertices along their common edges.
    footprint = set_precision(footprint, MESH_PRECISION_MM)
    prepare(footprint)
    for x, y, cell in hexagons(width, depth, pitch):
        corners = [mesh_point(point) for point in cell]
        hexagon = Polygon(corners)
        if footprint.covers(hexagon):
            yield x, y, corners
        elif footprint.intersects(hexagon):
            clipped = intersection(footprint, hexagon, grid_size=MESH_PRECISION_MM)
            for piece in polygon_parts(clipped):
                sample = piece.representative_point()
                for vertices in clipped_triangles(piece):
                    yield sample.x, sample.y, vertices


def split_surface_cells(cells, patches):
    tree = STRtree([footprint for _, footprint in patches])
    for x, y, corners in cells:
        cell = Polygon([mesh_point(point) for point in corners])
        indices = tree.query(cell)
        if not len(indices) or cell.area == 0:
            yield x, y, corners, None
            continue
        overlapping = []
        for index in indices:
            category, footprint = patches[index]
            clipped = intersection(cell, footprint, grid_size=MESH_PRECISION_MM)
            if clipped.area == 0:
                continue
            overlapping.append(footprint)
            for triangle in clipped_triangles(clipped):
                yield x, y, triangle, category
        if not overlapping:
            yield x, y, corners, None
            continue
        occupied = overlapping[0] if len(overlapping) == 1 else union_all(overlapping, grid_size=MESH_PRECISION_MM)
        remainder = difference(cell, occupied, grid_size=MESH_PRECISION_MM)
        for triangle in clipped_triangles(remainder):
            yield x, y, triangle, None


def make_grid(width, depth, shape, pitch, raster, px_per_mm, footprint=None, buildings=(), inlay=None):
    """Use a three-way cell junction so any subset of colors can have a manifold boundary."""
    points, point_ids, cells = [], {}, []
    patches = [(BUILDINGS + index, building.footprint) for index, building in enumerate(buildings)]
    if inlay is not None:
        patches.append((HOME, inlay))

    def point_id(point):
        point = mesh_point(point)
        if point not in point_ids:
            if patches:
                # Reuse shared intersections rounded one precision step apart.
                x, y = point
                for dx, dy in POINT_NEIGHBORS:
                    neighbor = (round(x + dx, 6), round(y + dy, 6))
                    previous = point_ids.get(neighbor)
                    if previous is not None and points[previous] == neighbor:
                        point_ids[point] = previous
                        return previous
            point_ids[point] = len(points)
            points.append(point)
        return point_ids[point]

    if footprint is None:
        clipped_cells = convex_cells(width, depth, shape, pitch)
        bottom_center = point_id((width / 2, depth / 2))
    else:
        clipped_cells = municipal_cells(width, depth, pitch, footprint)
        bottom_center = None
    cells_with_tags = split_surface_cells(clipped_cells, patches) if patches else (
        (x, y, cell, None) for x, y, cell in clipped_cells
    )
    for x, y, cell, patch in cells_with_tags:
        ids = tuple(dict.fromkeys(point_id(point) for point in cell))
        if len(ids) < 3:
            continue
        px = min(raster.shape[1] - 1, max(0, round(x * px_per_mm)))
        py = min(raster.shape[0] - 1, max(0, round((depth - y) * px_per_mm)))
        category = int(raster[py, px])
        cells.append((ids, category if patch is None or category == HOME else patch))
    if not cells:
        raise ValueError("The footprint contains no printable area at this scale.")
    return points, cells, bottom_center


class Mesh:
    def __init__(self):
        self.vertices = []
        self.triangles = []
        self._ids = {}

    def vertex(self, level, point):
        key = level, point
        if key not in self._ids:
            self._ids[key] = len(self.vertices)
            self.vertices.append(key)
        return self._ids[key]

    def cap(self, level, corners, reverse=False):
        ring = [self.vertex(level, point) for point in corners]
        for i in range(1, len(ring) - 1):
            a, b, c = ring[0], ring[i], ring[i + 1]
            self.triangles.append((a, c, b) if reverse else (a, b, c))

    def wall(self, start, end, low, high):
        a, b = self.vertex(low, start), self.vertex(low, end)
        c, d = self.vertex(high, end), self.vertex(high, start)
        self.triangles.extend(((a, b, c), (a, c, d)))


def material(category):
    return min(category, BUILDINGS)


def top_level(category):
    if category >= BUILDINGS:
        return 4
    return 3 if category == HOME else 2


def make_meshes(points, cells, bottom_center):
    counts = Counter(material(category) for _, category in cells)
    meshes = {category: Mesh() for category in sorted({0, *counts})}
    base = meshes[0]
    unmatched = {}

    def land_step(a, b, category):
        if category == 0:
            base.wall(a, b, 1, 2)
        else:
            meshes[category].wall(a, b, 1, top_level(category))

    for corners, cell_category in cells:
        category = material(cell_category)
        # Clipped cells can have collinear vertices. Rotate the fan so every
        # boundary segment still belongs to a nondegenerate triangle.
        for i, point in enumerate(corners):
            rotated = corners[i:] + corners[:i]
            if all(cross(points[point], points[a], points[b]) > 0 for a, b in zip(rotated[1:], rotated[2:])):
                break
        else:
            raise ValueError("A footprint cell is too small to triangulate. Try a different --detail-mm.")

        base.cap(1 if category else 2, rotated)
        if bottom_center is None:
            base.cap(0, rotated, reverse=True)
        if category:
            meshes[category].cap(1, rotated, reverse=True)
            meshes[category].cap(top_level(category), rotated)

        for a, b in edges(corners):
            previous = unmatched.pop((b, a), None)
            if previous is None:
                unmatched[(a, b)] = category
            elif previous != category:
                land_step(a, b, category)
                land_step(b, a, previous)

    for (a, b), category in unmatched.items():
        if bottom_center is not None:
            base.cap(0, (bottom_center, b, a))
        base.wall(a, b, 0, 1)
        land_step(a, b, category)
    return meshes, counts


def height_levels(elevations, base, max_height, raised_home, cells=(), buildings=()):
    span = float(np.ptp(elevations))
    room = max_height - base - SKIN_MM
    roof_points = {}
    for corners, category in cells:
        if category >= BUILDINGS:
            roof_points.setdefault(category - BUILDINGS, set()).update(corners)
    roof_rises = {index: min(buildings[index].rise, room / 2) for index in roof_points}
    home_rise = MARKER_RISE_MM if raised_home else 0
    reserved = max(home_rise, max(roof_rises.values(), default=0))
    # Reserve enough height for the material skin and the optional raised icon.
    surface = np.full_like(elevations, base)
    if span > 0:
        surface += (elevations - elevations.min()) * ((room - reserved) / span)
    top = surface + SKIN_MM
    roof = top.copy()
    for index, corners in roof_points.items():
        vertices = list(corners)
        roof[vertices] = np.maximum(roof[vertices], top[vertices].max() + roof_rises[index])
    return np.stack((np.zeros_like(surface), surface, top, top + home_rise, roof))
