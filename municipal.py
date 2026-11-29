"""Fit a WGS84 municipal boundary into the requested print dimensions."""

from math import cos, isfinite, radians
import json

from shapely import force_2d
from shapely.affinity import scale, translate
from shapely.geometry import shape

from map_data import Frame, MERCATOR_LIMIT, METERS_PER_DEGREE


NJ_BOUNDARY_SOURCE = "https://www.nj.gov/njgin/edata/boundaries/"
NJ_BOUNDARY_NAME = "New Jersey Office of GIS"


def read_boundary(path):
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("Expected a GeoJSON object for the municipal boundary.")
    if data.get("type") == "FeatureCollection":
        features = data.get("features", [])
        if len(features) != 1:
            raise ValueError("Select one municipality in the exported GeoJSON.")
        data = features[0]
    if isinstance(data, dict) and data.get("type") == "Feature":
        data = data.get("geometry")
    if not isinstance(data, dict) or data.get("type") not in {"Polygon", "MultiPolygon"} or "coordinates" not in data:
        raise ValueError("A municipal boundary must be a GeoJSON Polygon or MultiPolygon.")
    geometry = force_2d(shape(data))
    if geometry.is_empty or not geometry.is_valid:
        raise ValueError("The municipal boundary must be nonempty and have valid polygon rings.")
    return geometry


def fit_boundary(geometry, max_width, max_depth):
    west, south, east, north = geometry.bounds
    if not all(map(isfinite, (west, south, east, north))) or not (
        -MERCATOR_LIMIT < south < north < MERCATOR_LIMIT and -180 < west < east < 180
    ):
        raise ValueError("Boundary coordinates must be WGS84 longitude and latitude within Web Mercator.")
    latitude, longitude = (south + north) / 2, (west + east) / 2
    width_m = (east - west) * METERS_PER_DEGREE * cos(radians(latitude))
    depth_m = (north - south) * METERS_PER_DEGREE
    meters_per_mm = max(width_m / max_width, depth_m / max_depth)
    frame = Frame(latitude, longitude, width_m / meters_per_mm, depth_m / meters_per_mm, width_m / 1000)
    local = scale(translate(geometry, xoff=-west, yoff=-south), frame.mm_per_longitude,
                  frame.mm_per_latitude, origin=(0, 0))
    return frame, local
