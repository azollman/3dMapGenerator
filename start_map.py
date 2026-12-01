"""Look up a municipality by name and generate its printable relief map."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from unicodedata import normalize
from urllib.parse import urlencode

from shapely import union_all
from shapely.errors import ShapelyError
from shapely.geometry import Point, Polygon, mapping

from map_data import atomic_write, coordinates, download, fetch_overpass, rings
from municipal import read_boundary
from relief_map import HERE, main as export_map


PLACE_CACHE = HERE / ".terrain-cache" / "municipalities"
CENSUS_GEOCODER = "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
STREET_WORDS = {
    "avenue": "ave", "boulevard": "blvd", "circle": "cir", "court": "ct", "drive": "dr",
    "lane": "ln", "place": "pl", "road": "rd", "street": "st", "terrace": "ter", "way": "way",
    "north": "n", "south": "s", "east": "e", "west": "w",
}


def photon_search(params):
    url = os.environ.get("RELIEF_MAP_PHOTON_URL", "https://photon.komoot.io/api/")
    return json.loads(download(f"{url}?{urlencode(params, doseq=True)}", timeout=20))["features"]


def municipalities(query, cache):
    key = sha256(query.casefold().encode()).hexdigest()[:20]
    path = cache / f"search-{key}.json"
    if path.exists():
        return json.loads(path.read_bytes())
    features = photon_search({"q": query, "layer": ("city", "district", "locality"), "limit": 8})
    candidates = {}
    for feature in features:
        place = feature["properties"]
        point = feature.get("geometry", {}).get("coordinates", [])
        if (place.get("osm_key") in {"place", "boundary"} and place.get("osm_type") in {"R", "W", "N"}
                and isinstance(place.get("osm_id"), int) and place.get("name") and len(point) >= 2):
            candidates.setdefault((place["osm_type"], place["osm_id"]), {**place, "point": point[:2]})
    matches = list(candidates.values())
    name = municipality_key(query.split(",", 1)[0])
    exact = [place for place in matches if municipality_key(place["name"]) == name]
    if exact:
        matches = exact
    if matches:
        atomic_write(path, json.dumps(matches).encode())
    return matches


def place_label(place):
    parts = (place.get(key) for key in ("name", "county", "state", "country"))
    return ", ".join(dict.fromkeys(part for part in parts if part))


def municipality_key(value):
    value = " ".join(re.findall(r"[^\W_]+", value.casefold()))
    value = re.sub(r"^(?:city|town|village|township|borough|municipality) of ", "", value)
    return re.sub(r" (?:city|town|village|township|borough|municipality)$", "", value)


def choose_municipality(query, cache):
    matches = municipalities(query, cache)
    if not matches:
        raise ValueError("No mapped municipal boundary found. Try the municipality name with its state or country.")
    if len(matches) == 1 and municipality_key(matches[0]["name"]) == municipality_key(query.split(",", 1)[0]):
        return matches[0]
    print("Municipality matches:")
    for index, place in enumerate(matches, 1):
        print(f"  {index}. {place_label(place)}")
    choice = input("Choose a municipality by number: ").strip()
    if not choice.isdecimal() or not 1 <= int(choice) <= len(matches):
        raise ValueError("Choose a listed municipality or rerun with a more specific name.")
    return matches[int(choice) - 1]


def boundary_rings(paths):
    joined = list(rings(paths))
    if sum(len(path) - 1 for path in joined) != sum(len(path) - 1 for path in paths):
        raise ValueError("OpenStreetMap returned an incomplete boundary ring for this municipality.")
    return [Polygon([(lon, lat) for lat, lon in ring]) for ring in joined]


def boundary_geometry(element):
    if element["type"] == "way":
        outer_paths, inner_paths = [coordinates(element.get("geometry", []))], []
    else:
        outer_paths, inner_paths = [], []
        for member in element.get("members", []):
            role = member.get("role", "")
            if role not in {"outer", "inner", ""} or member["type"] == "node":
                continue
            if member["type"] != "way" or not member.get("geometry"):
                raise ValueError("OpenStreetMap returned a boundary member without way geometry.")
            paths = inner_paths if role == "inner" else outer_paths
            paths.append(coordinates(member["geometry"]))
    outers = boundary_rings(outer_paths)
    holes = defaultdict(list)
    for inner in boundary_rings(inner_paths):
        owners = [i for i, outer in enumerate(outers) if outer.covers(inner)]
        if not owners:
            raise ValueError("OpenStreetMap returned a boundary hole outside its outer polygon.")
        owner = min(owners, key=lambda i: outers[i].area)
        holes[owner].append(inner.exterior.coords)
    geometry = union_all([Polygon(outer.exterior.coords, holes[i]) for i, outer in enumerate(outers)])
    if geometry.is_empty or not geometry.is_valid or geometry.geom_type not in {"Polygon", "MultiPolygon"}:
        raise ValueError("OpenStreetMap did not return a valid polygon for this municipality.")
    return geometry


def municipality_boundary(place, cache):
    kind = {"R": "relation", "W": "way", "N": "node"}[place["osm_type"]]
    identifier = place["osm_id"]
    path = cache / f"{kind}-{identifier}.geojson"
    if not path.exists():
        element = find_boundary(place, kind, identifier)
        geometry = boundary_geometry(element)
        atomic_write(path, json.dumps(mapping(geometry)).encode())
    return path, read_boundary(path)


def fetch_boundary(kind, identifier):
    query = f"[out:json][timeout:25];{kind}({identifier});out geom;"
    _, elements = fetch_overpass(query, "municipal boundary")
    return next((item for item in elements if item.get("id") == identifier and item.get("type") == kind), None)


def find_boundary(place, kind, identifier):
    if kind != "node":
        element = fetch_boundary(kind, identifier)
        if element and element.get("tags", {}).get("boundary") == "administrative":
            return element

    longitude, latitude = place["point"]
    query = (f"[out:json][timeout:20];is_in({latitude:.6f},{longitude:.6f})->.containing;"
             f"(rel(pivot.containing)[boundary=administrative];way(pivot.containing)[boundary=administrative];);out tags;")
    _, candidates = fetch_overpass(query, "administrative areas for the selected town")
    wanted = municipality_key(place["name"])
    keys = ("name", "official_name", "name:en", "alt_name", "short_name")
    matches = [item for item in candidates if any(
        municipality_key(name) == wanted for key in keys for name in item.get("tags", {}).get(key, "").split(";")
    )]
    if len(matches) == 1:
        element = fetch_boundary(matches[0]["type"], matches[0]["id"])
        if element:
            return element
    raise ValueError("Could not identify a unique administrative boundary for this place. Use a specific municipality name or supply its GeoJSON to relief_map.py.")


def address_key(value):
    street = re.split(r",|\s+(?:apt|suite|unit)\b|#", value.casefold(), maxsplit=1)[0]
    return tuple(STREET_WORDS.get(word, word) for word in re.findall(r"[^\W_]+", street))


def match_address(address, place, boundary):
    # An address lookup is user-triggered. Its text and result bypass the public cache.
    wanted = address_key(address)
    query = f"{address}, {place_label(place)}" if "," not in address else address
    bounds = ",".join(f"{n:.6f}" for n in boundary.bounds)
    try:
        features = photon_search({"q": query, "bbox": bounds, "limit": 5, "layer": "house"})
    except (OSError, ValueError, KeyError):
        features = []
    matches = set()
    for feature in features:
        tags = feature["properties"]
        street = tags.get("street") or tags.get("locality")
        number = tags.get("housenumber")
        if not street or not number:
            continue
        if wanted in {address_key(f"{number} {street}"), address_key(f"{street} {number}")}:
            lon, lat = feature["geometry"]["coordinates"][:2]
            if boundary.contains(Point(lon, lat)):
                matches.add((lat, lon))
    if len(matches) == 1:
        return matches.pop(), "OpenStreetMap"
    if matches:
        raise ValueError("The address matched more than one location inside the municipality. Use a more specific address or the local preview picker.")
    if place.get("countrycode", "").upper() in {"US", "PR"}:
        point = census_address(address, place, boundary)
        if point is not None:
            return point, "U.S. Census Geocoder (approximate street location)"
    raise ValueError("Could not match the address inside this municipality. Check the address or generate a preview and place the marker there.")


def census_address(address, place, boundary):
    full_address = address if "," in address else f"{address}, {place['name']}, {place.get('state', '')}"
    query = urlencode({"address": full_address, "benchmark": "Public_AR_Current", "format": "json"})
    try:
        data = json.loads(download(f"{CENSUS_GEOCODER}?{query}", timeout=20))
        matches = data["result"]["addressMatches"]
    except (OSError, ValueError, KeyError):
        return None
    wanted = address_key(address)
    points = set()
    for match in matches:
        if wanted in census_address_keys(match):
            lon, lat = match["coordinates"]["x"], match["coordinates"]["y"]
            if boundary.contains(Point(lon, lat)):
                points.add((lat, lon))
    return points.pop() if len(points) == 1 else None


def census_address_keys(match):
    # The Census may add a registered street direction the user omitted.
    full = address_key(match.get("matchedAddress", ""))
    components = match.get("addressComponents", {})
    prefix = address_key(components.get("preDirection") or "")
    suffix = address_key(components.get("suffixDirection") or "")
    keys = {full}
    if prefix and full[1:1 + len(prefix)] == prefix:
        keys.add(full[:1] + full[1 + len(prefix):])
    if suffix:
        keys |= {key[:-len(suffix)] for key in keys if key[-len(suffix):] == suffix}
    return keys


def default_output(place, has_home):
    description = " ".join(dict.fromkeys(part for part in (place["name"], place.get("state")) if part))
    ascii_name = normalize("NFKD", description).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:72] or f"municipality-{place['osm_id']}"
    suffix = "-with-home" if has_home else ""
    return HERE / "output" / f"{slug}-municipal{suffix}.3mf"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("municipality", nargs="?", help="municipality name with state or country when needed")
    parser.add_argument("--address", help="optional address sent to Photon or the U.S. Census Geocoder")
    parser.add_argument("--size-mm", default="220x220", help="maximum width and depth of the print (default 220x220)")
    parser.add_argument("--no-buildings", action="store_true", help="omit raised building footprints")
    parser.add_argument("--output", type=Path, help="output path for the 3MF and preview")
    args = parser.parse_args(argv)
    try:
        interactive = args.municipality is None
        query = (args.municipality or input("Municipality (include state or country if needed): ")).strip()
        if not query:
            raise ValueError("Enter a municipality name.")
        place = choose_municipality(query, PLACE_CACHE)
        print(f"Using {place_label(place)}.", flush=True)
        path, boundary = municipality_boundary(place, PLACE_CACHE)
        address = args.address
        if address is None and interactive:
            address = input("Home street address (optional, sent to the geocoder): ").strip()
        output = args.output or default_output(place, bool(address))
        export_args = ["--boundary", str(path), "--title", place_label(place), "--size-mm", args.size_mm,
                       "--output", str(output)]
        if args.no_buildings:
            export_args.append("--no-buildings")
        if address:
            (latitude, longitude), source = match_address(address, place, boundary)
            print(f"Placed the home marker using {source}.", flush=True)
            export_args.extend([f"--home={latitude:.8f},{longitude:.8f}", "--home-icon", "dot", "--home-size-mm", "1"])
        return export_map(export_args)
    except (EOFError, KeyboardInterrupt):
        return 1
    except (OSError, ValueError, KeyError, ShapelyError) as error:
        print(f"Could not start the map: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
