"""Prepare printable footprints and roof heights from OpenStreetMap buildings."""

from dataclasses import dataclass
import re

from shapely import intersection, make_valid, minimum_rotated_rectangle, union_all
from shapely.geometry import Polygon
from shapely.strtree import STRtree

from map_data import coordinates, rings
from relief_mesh import MESH_PRECISION_MM, polygon_parts


@dataclass(frozen=True)
class Building:
    footprint: Polygon
    rise: float


def building_height(tags):
    height = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(m|ft|')?\s*", tags.get("height", ""))
    if height and float(height[1]) > 0:
        return float(height[1]) * (0.3048 if height[2] in {"ft", "'"} else 1)
    levels = re.fullmatch(r"\s*([1-9]\d*)\s*", tags.get("building:levels", ""))
    return 3.0 * int(levels[1]) if levels else 7.0


def building_rings(elements):
    ways = []
    relation_members = set()
    for element in elements:
        tags = element.get("tags", {})
        if tags.get("building") in {None, "no", "demolished", "razed", "proposed", "construction"} or tags.get("location") == "underground":
            continue
        if element["type"] == "way":
            ways.append(element)
        elif element["type"] == "relation" and tags.get("type") == "multipolygon":
            members = [m for m in element.get("members", []) if m["type"] == "way" and m.get("geometry")]
            outer = list(rings(coordinates(member["geometry"]) for member in members if member.get("role") != "inner"))
            if outer:
                inner = list(rings(coordinates(member["geometry"]) for member in members if member.get("role") == "inner"))
                relation_members.update(member["ref"] for member in members)
                yield outer, inner, tags
    for element in ways:
        path = coordinates(element.get("geometry", []))
        if element["id"] not in relation_members and len(path) >= 4 and path[0] == path[-1]:
            yield [path], [], element["tags"]


def printable(polygon):
    if polygon.area < 0.16:
        return False
    corners = list(minimum_rotated_rectangle(polygon).exterior.coords)
    return min((ax - bx) ** 2 + (ay - by) ** 2 for (ax, ay), (bx, by) in zip(corners, corners[1:])) >= 0.36 ** 2


def prepare_buildings(frame, elements, footprint, home, pitch):
    # Preserve a narrow strip of land at the print edge. A building touching
    # the edge at a single point would create intersecting vertical walls.
    available = footprint.buffer(-0.02, join_style="mitre")
    if home:
        available = available.difference(Polygon(home).buffer(pitch))
    polygons, rises = [], []
    for outer, inner, tags in building_rings(elements):
        holes = [Polygon([frame.to_mm(*point) for point in ring]) for ring in inner]
        rise = min(2.8, max(0.7, building_height(tags) / frame.meters_per_mm * 1.7))
        for ring in outer:
            exterior = Polygon([frame.to_mm(*point) for point in ring])
            candidate = Polygon(exterior.exterior.coords, [p.exterior.coords for p in holes if exterior.covers(p)])
            if not candidate.is_valid:
                candidate = make_valid(candidate)
            for piece in polygon_parts(candidate):
                clipped = intersection(piece, available, grid_size=MESH_PRECISION_MM)
                for polygon in polygon_parts(clipped):
                    if printable(polygon):
                        polygons.append(polygon)
                        rises.append(rise)
    if not polygons:
        return []
    tree = STRtree(polygons)
    # Close sub-printable gaps so outlines touching at a corner or wall
    # become one solid. This also avoids zero-width seams between roofs.
    gap = 0.005
    expanded = [polygon.buffer(gap, join_style="mitre") for polygon in polygons]
    merged = union_all(expanded, grid_size=MESH_PRECISION_MM).buffer(0.001 - gap, join_style="mitre")
    merged = intersection(merged, available, grid_size=MESH_PRECISION_MM)
    return [Building(polygon, max(rises[i] for i in tree.query(polygon, predicate="intersects")))
            for polygon in polygon_parts(merged)]
