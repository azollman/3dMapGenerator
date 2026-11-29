"""Create a multicolor terrain relief for a 300 × 300 mm 3D printer."""

import argparse
from math import isfinite
from pathlib import Path
import re
import sys

import numpy as np
from shapely.errors import ShapelyError
from shapely.geometry import Polygon

from buildings import prepare_buildings
from map_data import BUILDINGS, GREEN, HOME, MERCATOR_LIMIT, STREETS, WATER, Frame, category_raster, elevations, load_osm
from municipal import NJ_BOUNDARY_NAME, NJ_BOUNDARY_SOURCE, fit_boundary, read_boundary
from relief_export import DEFAULT_COLORS, PARTS, dimensions, write_3mf, write_picker, write_preview
from relief_mesh import MARKER_RISE_MM, SKIN_MM, height_levels, make_grid, make_meshes, marker_polygon, outline


SOUTH_ORANGE = (40.7477, -74.2615)
HERE = Path(__file__).resolve().parent
SOUTH_ORANGE_BOUNDARY = HERE / "data" / "south-orange.geojson"


def pair(value, separator):
    try:
        first, second = (float(part) for part in value.lower().split(separator))
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"Expected two numbers separated by {separator!r}.") from error
    if not all(isfinite(v) for v in (first, second)):
        raise argparse.ArgumentTypeError("Both numbers must be finite.")
    return first, second


def color(value):
    if not re.fullmatch(r"#?[0-9A-Fa-f]{6}", value):
        raise argparse.ArgumentTypeError("Use a six-digit RGB color such as '#347FA8'.")
    return "#" + value.lstrip("#").upper()


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--center", type=lambda v: pair(v, ","), metavar="LAT,LON", help="center for a regular crop, default South Orange, NJ")
    parser.add_argument("--title", help="model name, default South Orange or Terrain map")
    parser.add_argument("--size-mm", type=lambda v: pair(v, "x"), default=(220, 220), metavar="WIDTHxDEPTH",
                        help="model bounds in mm (default 220x220, maximum 300x300)")
    parser.add_argument("--shape", choices=("municipal", "rectangle", "ellipse", "hexagon"),
                        help="default municipal for South Orange, or rectangle when setting a crop center or coverage")
    parser.add_argument("--boundary", type=Path, metavar="FILE.GEOJSON", help="WGS84 municipal outline for a different town")
    parser.add_argument("--coverage-km", type=float, help="east–west width of a regular crop (default 4.2)")
    parser.add_argument("--base-mm", type=float, default=4, help="minimum thickness of the solid base (default 4)")
    parser.add_argument("--max-height-mm", type=float, default=24, help="total height limit including the base and marker (default 24)")
    parser.add_argument("--detail-mm", type=float, default=0.75, help="surface feature sampling interval (default 0.75)")
    parser.add_argument("--road-scale", type=float, default=1, help="multiply the printed width of all streets (default 1)")
    parser.add_argument("--no-buildings", dest="buildings", action="store_false", help="omit raised OpenStreetMap buildings")
    parser.add_argument("--home", type=lambda v: pair(v, ","), metavar="LAT,LON", help="place the home marker at these coordinates")
    parser.add_argument("--home-icon", choices=("house", "heart", "dot"), default="house", help="raised house, flush heart, or flush dot (default house)")
    parser.add_argument("--home-size-mm", type=float, help="icon height or dot diameter (default 7 mm for house and heart, 0.8 mm for dot)")
    parser.add_argument("--land-color", type=color, default=DEFAULT_COLORS[0])
    parser.add_argument("--streets-color", type=color, default=DEFAULT_COLORS[STREETS])
    parser.add_argument("--water-color", type=color, default=DEFAULT_COLORS[WATER])
    parser.add_argument("--green-color", type=color, default=DEFAULT_COLORS[GREEN])
    parser.add_argument("--buildings-color", type=color, default=DEFAULT_COLORS[BUILDINGS])
    parser.add_argument("--home-color", type=color, help="defaults to the streets color for houses or deep red for inlays")
    parser.add_argument("--output", type=Path, metavar="FILE.3MF", help="model output path (a clickable preview is saved beside it)")
    parser.add_argument("--offline", action="store_true", help="use cached data without network requests")
    parser.add_argument("--cache-dir", type=Path, default=HERE / ".terrain-cache", help="cache directory for public map and elevation data")
    parser.add_argument("--osm-json", type=Path, help="local Overpass JSON file downloaded with 'out geom'")
    args = parser.parse_args(argv)
    smallest_icon = 0.45 if args.home_icon == "dot" else 4
    if args.home_size_mm is None:
        args.home_size_mm = 0.8 if args.home_icon == "dot" else 7
    width, depth = args.size_mm
    latitude, longitude = args.center or SOUTH_ORANGE
    regular_crop = args.center is not None or args.coverage_km is not None
    if args.shape is None:
        args.shape = "rectangle" if regular_crop and args.boundary is None else "municipal"
    is_municipal = args.shape == "municipal"
    if is_municipal and regular_crop:
        parser.error("A municipal footprint uses the boundary for its center and coverage. Choose a regular shape to set --center or --coverage-km.")
    if args.boundary and not is_municipal:
        parser.error("--boundary requires the municipal footprint shape.")
    is_south_orange = args.boundary is None and (latitude, longitude) == SOUTH_ORANGE
    args.title = args.title or ("South Orange, NJ" if is_south_orange else "Terrain map")
    output_name = "terrain.3mf"
    if is_south_orange:
        output_name = "south-orange-municipal.3mf" if is_municipal else "south-orange.3mf"
    args.output = args.output or HERE / "output" / output_name
    limits = (
        (20 <= width <= 300 and 20 <= depth <= 300, "--size-mm must be between 20 and 300 mm on both axes."),
        (-MERCATOR_LIMIT < latitude < MERCATOR_LIMIT and -180 < longitude < 180, "--center must be within supported Web Mercator bounds."),
        (3 <= args.base_mm < args.max_height_mm <= 29.99, "Use a base of at least 3 mm and a total height of at most 29.99 mm."),
        (0.55 <= args.detail_mm <= 2, "--detail-mm must be between 0.55 and 2 mm."),
        (0.7 <= args.road_scale <= 2.5, "--road-scale must be between 0.7 and 2.5."),
        (smallest_icon <= args.home_size_mm <= 18, f"--home-size-mm must be between {smallest_icon:g} and 18 mm for this icon."),
        (args.output.suffix.lower() == ".3mf", "--output must end in .3mf."),
    )
    for condition, message in limits:
        if not condition:
            parser.error(message)
    minimum = args.base_mm + SKIN_MM + (MARKER_RISE_MM if args.home and args.home_icon == "house" else 0)
    if not args.max_height_mm > minimum:
        parser.error(f"--max-height-mm must exceed {minimum:g} mm to fit the base and surface layers.")
    footprint = None
    if is_municipal:
        try:
            footprint_geo = read_boundary(args.boundary or SOUTH_ORANGE_BOUNDARY)
            frame, footprint = fit_boundary(footprint_geo, width, depth)
        except (OSError, ValueError, TypeError, ShapelyError) as error:
            parser.error(f"Could not load municipal boundary: {error}")
    else:
        coverage = args.coverage_km if args.coverage_km is not None else 4.2
        if not (0.25 <= coverage <= 25 and coverage * depth / width <= 25):
            parser.error("Use 0.25 to 25 km of width and no more than 25 km of depth.")
        frame = Frame(latitude, longitude, width, depth, coverage)
    padding = max(300 / frame.meters_per_mm, max(frame.width, frame.depth) * 0.08)
    south, west, north, east = frame.bounds(padding)
    if not (-MERCATOR_LIMIT < south < north < MERCATOR_LIMIT and -180 < west < east < 180):
        parser.error("The padded crop must stay within Web Mercator and on one side of the antimeridian.")
    return args, frame, footprint


def picker_command(argv, output_name):
    keep = []
    skip = False
    for arg in argv:
        if skip:
            skip = False
        elif arg in {"--home", "--output"}:
            skip = True
        elif not arg.startswith(("--home=", "--output=")):
            keep.append(arg)
    target = Path("output") / (Path(output_name).stem.removesuffix("-with-home") + "-with-home.3mf")
    keep += ["--output", str(target)]

    def quote(arg):
        return arg if re.fullmatch(r"[A-Za-z0-9.,_:/=\-\\]+", arg) else "'" + arg.replace("'", "''") + "'"

    return "python relief_map.py " + " ".join(quote(arg) for arg in keep)


def generate(args, frame, footprint, argv):
    default_home_color = args.streets_color if args.home_icon == "house" else "#AD334D"
    colors = {0: args.land_color, STREETS: args.streets_color, WATER: args.water_color,
              GREEN: args.green_color, BUILDINGS: args.buildings_color, HOME: args.home_color or default_home_color}
    actual_outline = footprint if footprint is not None else Polygon(outline(frame.width, frame.depth, args.shape))
    home = None
    if args.home:
        home = marker_polygon(frame.to_mm(*args.home), args.home_size_mm, actual_outline, args.home_icon)
    inset = Polygon(home) if home and args.home_icon != "house" else None
    raised_home = home if inset is None else None

    print(f"Preparing {args.title} ({frame.width:.2f} x {frame.depth:.2f} mm, {frame.coverage_km:.2f} km across).", flush=True)
    elements = load_osm(frame, args.cache_dir, args.offline, args.osm_json)
    buildings = []
    if args.buildings:
        building_elements = elements if args.osm_json else load_osm(frame, args.cache_dir, args.offline, buildings=True)
        buildings = prepare_buildings(frame, building_elements, actual_outline, home, args.detail_mm)
        print(f"Found {len(buildings):,} printable building outlines in this crop.", flush=True)
    mask, pixels_per_mm = category_raster(frame, elements, args.road_scale, raised_home)
    print("Building terrain and color meshes...", flush=True)
    points, cells, center = make_grid(frame.width, frame.depth, args.shape, args.detail_mm,
                                     mask, pixels_per_mm, footprint, buildings, inset)
    dem = elevations(frame, np.array(points), args.cache_dir, args.offline)
    heights = height_levels(dem, args.base_mm, args.max_height_mm, bool(raised_home), cells, buildings)
    meshes, _ = make_meshes(points, cells, center)
    if args.home and HOME not in meshes:
        raise ValueError("The selected resolution missed the home marker. Increase --home-size-mm or reduce --detail-mm.")
    width, depth, height = dimensions(meshes, points, heights)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    boundary_credit = None
    if footprint is not None and args.boundary is None:
        boundary_credit = NJ_BOUNDARY_NAME, NJ_BOUNDARY_SOURCE
    write_3mf(args.output, args.title, frame, meshes, points, heights, colors, boundary_credit)
    image = args.output.with_suffix(".preview.png")
    preview = args.output.with_suffix(".preview.html")
    write_preview(image, frame, points, cells, heights, colors)
    write_picker(preview, image, args.title, frame, actual_outline, height, meshes, colors,
                 picker_command(argv, args.output.name), boundary_credit)

    print(f"Model: {args.output.resolve()}")
    print(f"Preview: {preview.resolve()}")
    print(f"Size: {width:.2f} x {depth:.2f} x {height:.2f} mm, {args.base_mm:g} mm minimum base")
    print("Parts: " + ", ".join(PARTS[c] for c in PARTS if c in meshes))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    args, frame, footprint = parse_args(argv)
    try:
        generate(args, frame, footprint, argv)
    except (OSError, ValueError, ShapelyError) as error:
        print(f"Could not build terrain: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
