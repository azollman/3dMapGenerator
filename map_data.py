"""Download and project the geographic layers used by the relief model."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from gzip import decompress
from hashlib import sha256
from io import BytesIO
from math import cos, floor, log2, radians
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import json
import sys

import numpy as np
from PIL import Image, ImageDraw


METERS_PER_DEGREE = 111_319.4908
MERCATOR_LIMIT = 85.05112878
TILE_ROOT = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium"
OVERPASS = (
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
)
ROAD_WIDTHS = {
    "motorway": 2.1, "trunk": 2.0, "primary": 1.85, "secondary": 1.65,
    "tertiary": 1.50, "residential": 1.25, "living_street": 1.25,
    "unclassified": 1.25, "pedestrian": 1.15,
}
GREEN_FILTERS = {
    "leisure": {"park", "garden", "nature_reserve", "golf_course", "recreation_ground"},
    "landuse": {"forest", "grass", "meadow", "recreation_ground", "village_green", "orchard"},
    "natural": {"wood", "grassland", "heath", "scrub"},
}
WATER, STREETS, GREEN, HOME, BUILDINGS = 1, 2, 3, 4, 5


@dataclass(frozen=True)
class Frame:
    latitude: float
    longitude: float
    width: float
    depth: float
    coverage_km: float

    @property
    def meters_per_mm(self):
        return self.coverage_km * 1000 / self.width

    @property
    def mm_per_latitude(self):
        return METERS_PER_DEGREE / self.meters_per_mm

    @property
    def mm_per_longitude(self):
        return self.mm_per_latitude * cos(radians(self.latitude))

    def to_mm(self, latitude, longitude):
        return (
            (longitude - self.longitude) * self.mm_per_longitude + self.width / 2,
            (latitude - self.latitude) * self.mm_per_latitude + self.depth / 2,
        )

    def to_geo(self, x, y):
        return (
            self.latitude + (y - self.depth / 2) / self.mm_per_latitude,
            self.longitude + (x - self.width / 2) / self.mm_per_longitude,
        )

    def bounds(self, padding=0):
        south, west = self.to_geo(-padding, -padding)
        north, east = self.to_geo(self.width + padding, self.depth + padding)
        return south, west, north, east


def download(url, timeout):
    request = Request(url, headers={"User-Agent": "LocalReliefMap/1.0 (personal terrain print)", "Accept-Encoding": "gzip"})
    with urlopen(request, timeout=timeout) as response:
        content = response.read()
        return decompress(content) if response.headers.get("Content-Encoding") == "gzip" else content


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def overpass_query(bounds, buildings=False):
    box = ",".join(f"{v:.6f}" for v in bounds)
    if buildings:
        return f"[out:json][timeout:25][bbox:{box}];(way[building];rel[type=multipolygon][building];);out geom;"
    return (f"[out:json][timeout:20][bbox:{box}];(way[highway];way[waterway];way[natural];"
            "way[landuse];way[leisure];rel[natural=water];rel[waterway=riverbank];rel[leisure];rel[landuse];);out geom;")


def osm_elements(content):
    data = json.loads(content)
    if not isinstance(data.get("elements"), list) or data.get("remark"):
        raise ValueError(data.get("remark") or "expected an Overpass JSON response with geometry")
    return data["elements"]


def load_osm(frame, cache, offline=False, source=None, *, buildings=False):
    if source is not None:
        return osm_elements(source.read_bytes())
    padding = max(300 / frame.meters_per_mm, max(frame.width, frame.depth) * 0.08)
    bounds = frame.bounds(padding)
    query = overpass_query(bounds, buildings)
    key = sha256(query.encode()).hexdigest()[:20]
    path = cache / "osm" / f"{key}.json"
    if path.exists():
        return osm_elements(path.read_bytes())
    layer = "building footprints" if buildings else "streets, water and green spaces"
    if offline:
        remedy = "Run online, use --osm-json, or pass --no-buildings." if buildings else "Run online or use --osm-json."
        raise ValueError(f"OSM {layer} for this crop are missing from the cache. {remedy}")

    areas = list(building_query_areas(frame, bounds)) if buildings else [bounds]
    if len(areas) == 1:
        content, elements = fetch_overpass(query, layer)
    else:
        unique = {}
        for area in areas:
            _, found = fetch_overpass(overpass_query(area, buildings=True), layer)
            unique.update(((element["type"], element["id"]), element) for element in found)
        elements = list(unique.values())
        content = json.dumps({"elements": elements}, separators=(",", ":")).encode()
    atomic_write(path, content)
    return elements


def building_query_areas(frame, bounds):
    south, west, north, east = bounds
    width_km = (east - west) * frame.mm_per_longitude * frame.meters_per_mm / 1000
    depth_km = (north - south) * frame.mm_per_latitude * frame.meters_per_mm / 1000
    if width_km * depth_km <= 18:
        yield bounds
    elif width_km >= depth_km:
        middle = (east + west) / 2
        yield from building_query_areas(frame, (south, west, north, middle))
        yield from building_query_areas(frame, (south, middle, north, east))
    else:
        middle = (north + south) / 2
        yield from building_query_areas(frame, (south, west, middle, east))
        yield from building_query_areas(frame, (middle, west, north, east))


def fetch_overpass(query, layer):
    errors = []
    for endpoint in OVERPASS:
        print(f"Fetching {layer} from {endpoint.split('/')[2]}...", file=sys.stderr)
        try:
            content = download(f"{endpoint}?{urlencode({'data': query})}", timeout=45)
            return content, osm_elements(content)
        except (OSError, ValueError) as error:
            errors.append(f"{endpoint.split('/')[2]}: {error}")
    raise ValueError("All OpenStreetMap requests failed. " + " | ".join(errors))


def load_tile(cache, offline, zoom, x, y):
    suffix = f"{zoom}/{x}/{y}.png"
    path = cache / "elevation" / suffix
    content = path.read_bytes() if path.exists() else None
    if content is None:
        if offline:
            raise ValueError(f"Missing elevation tile {suffix}. Run without --offline to fetch it.")
        content = download(f"{TILE_ROOT}/{suffix}", timeout=25)
        with Image.open(BytesIO(content)) as image:
            image.verify()
        atomic_write(path, content)
    with Image.open(BytesIO(content)) as image:
        rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    if rgb.shape != (256, 256, 3):
        raise ValueError(f"Unexpected dimensions in elevation tile {suffix}.")
    return rgb[:, :, 0] * 256 + rgb[:, :, 1] + rgb[:, :, 2] / 256 - 32768


def elevations(frame, points, cache, offline):
    latitude, longitude = frame.to_geo(points[:, 0], points[:, 1])
    desired_meters_per_pixel = frame.meters_per_mm * max(frame.width, frame.depth) / 800
    meters_per_world = METERS_PER_DEGREE * 360 * cos(radians(frame.latitude))
    zoom = max(8, min(14, floor(log2(meters_per_world / (256 * desired_meters_per_pixel)))))
    scale = 256 * (2 ** zoom)
    px = (longitude + 180) / 360 * scale - 0.5
    py = (1 - np.arcsinh(np.tan(np.radians(latitude))) / np.pi) / 2 * scale - 0.5
    px = np.clip(px, 0, scale - 1.001)
    py = np.clip(py, 0, scale - 1.001)
    ix, iy = np.floor(px).astype(int), np.floor(py).astype(int)
    start_x, end_x = ix.min() // 256, (ix.max() + 1) // 256
    start_y, end_y = iy.min() // 256, (iy.max() + 1) // 256
    coordinates = [(x, y) for x in range(start_x, end_x + 1) for y in range(start_y, end_y + 1)]
    mosaic = np.empty(((end_y - start_y + 1) * 256, (end_x - start_x + 1) * 256), dtype=np.float32)

    def get_tile(coordinate):
        x, y = coordinate
        return load_tile(cache, offline, zoom, x, y)

    with ThreadPoolExecutor(max_workers=6) as pool:
        for (x, y), tile in zip(coordinates, pool.map(get_tile, coordinates)):
            col, row = (x - start_x) * 256, (y - start_y) * 256
            mosaic[row:row + 256, col:col + 256] = tile

    fx, fy = px - ix, py - iy
    ix, iy = ix - start_x * 256, iy - start_y * 256
    north = mosaic[iy, ix] * (1 - fx) + mosaic[iy, ix + 1] * fx
    south = mosaic[iy + 1, ix] * (1 - fx) + mosaic[iy + 1, ix + 1] * fx
    return north * (1 - fy) + south * fy


def area_category(tags):
    if tags.get("natural") == "water" or tags.get("waterway") == "riverbank" or tags.get("landuse") in {"reservoir", "basin"}:
        return WATER
    if any(tags.get(key) in values for key, values in GREEN_FILTERS.items()):
        return GREEN
    return None


def coordinates(geometry):
    return [(point["lat"], point["lon"]) for point in geometry]


def rings(paths):
    """Join the ways of an OSM relation into closed rings, in either direction."""
    pending = {index: path for index, path in enumerate(paths) if len(path) > 1}
    endpoints = {}
    for index, path in pending.items():
        for point in {path[0], path[-1]}:
            endpoints.setdefault(point, []).append(index)
    while pending:
        _, path = pending.popitem()
        path = path.copy()
        while path[0] != path[-1]:
            end = path[-1]
            index = next((i for i in endpoints[end] if i in pending), None)
            if index is None:
                break
            segment = pending.pop(index)
            path.extend(segment[1:] if segment[0] == end else segment[-2::-1])
        if len(path) >= 4 and path[0] == path[-1]:
            yield path


def category_raster(frame, elements, road_scale, home):
    px_per_mm = max(4, 1000 / max(frame.width, frame.depth))
    size = (round(frame.width * px_per_mm) + 1, round(frame.depth * px_per_mm) + 1)
    green, water, streets, bridges = [Image.new("L", size) for _ in range(4)]
    masks = {GREEN: green, WATER: water}
    ignored_areas = set()

    def pixels(x, y):
        return x * px_per_mm, (frame.depth - y) * px_per_mm

    def project(path):
        return [pixels(*frame.to_mm(lat, lon)) for lat, lon in path]

    def line(mask, points, width):
        pen = ImageDraw.Draw(mask)
        diameter = max(1, round(width * px_per_mm))
        pen.line(points, fill=255, width=diameter, joint="curve")
        radius = diameter / 2
        for x, y in points:
            pen.ellipse((x - radius, y - radius, x + radius, y + radius), fill=255)

    for element in elements:
        category = area_category(element.get("tags", {}))
        if element["type"] != "relation" or category is None:
            continue
        members = [m for m in element.get("members", []) if m["type"] == "way" and m.get("geometry")]
        outer = list(rings(coordinates(m["geometry"]) for m in members if m.get("role") != "inner"))
        if not outer:
            continue
        inner = rings(coordinates(m["geometry"]) for m in members if m.get("role") == "inner")
        relation = Image.new("L", size)
        pen = ImageDraw.Draw(relation)
        for ring in outer:
            pen.polygon(project(ring), fill=255)
        for ring in inner:
            pen.polygon(project(ring), fill=0)
        masks[category].paste(255, mask=relation)
        ignored_areas.update((m["ref"], category) for m in members)

    for element in elements:
        if element["type"] != "way" or len(element.get("geometry", [])) < 2:
            continue
        points = project(coordinates(element["geometry"]))
        tags = element.get("tags", {})
        category = area_category(tags)
        if category is not None and points[0] == points[-1] and (element["id"], category) not in ignored_areas:
            ImageDraw.Draw(masks[category]).polygon(points, fill=255)
        road = tags.get("highway", "").removesuffix("_link")
        tunnel = tags.get("tunnel", "no") != "no" or tags.get("covered") == "yes"
        if road in ROAD_WIDTHS and not tunnel:
            mask = bridges if tags.get("bridge", "no") != "no" else streets
            if tags.get("area") == "yes" and points[0] == points[-1]:
                ImageDraw.Draw(mask).polygon(points, fill=255)
            else:
                line(mask, points, ROAD_WIDTHS[road] * road_scale)
        if tags.get("waterway") in {"river", "stream", "canal"} and not tunnel:
            line(water, points, 1.05 if tags["waterway"] == "stream" else 1.65)

    image = Image.new("L", size)
    image.paste(GREEN, mask=green)
    image.paste(STREETS, mask=streets)
    image.paste(WATER, mask=water)
    image.paste(STREETS, mask=bridges)
    if home:
        ImageDraw.Draw(image).polygon([pixels(x, y) for x, y in home], fill=HOME)
    return np.asarray(image), px_per_mm
