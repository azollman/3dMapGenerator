"""Export a registered 3MF and a local, clickable coordinate preview."""

from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote
from xml.sax.saxutils import quoteattr
from zipfile import ZIP_DEFLATED, ZipFile
import json

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from shapely.geometry import Polygon

from map_data import BUILDINGS, GREEN, HOME, STREETS, WATER, atomic_write
from relief_mesh import material, top_level


PARTS = {0: "Land and base", STREETS: "Streets", WATER: "Water", GREEN: "Green spaces", BUILDINGS: "Buildings", HOME: "Home"}
DEFAULT_COLORS = {0: "#EEDCC0", STREETS: "#48454C", WATER: "#337EAC", GREEN: "#50794E", BUILDINGS: "#B78060"}
OSM_CREDIT = "© OpenStreetMap contributors (https://www.openstreetmap.org/copyright)"
ELEVATION_CREDIT = "Mapzen Terrain Tiles (https://registry.opendata.aws/terrain-tiles/)"


def write_3mf(path, title, frame, meshes, points, heights, colors, boundary_credit=None):
    content_types = '''<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
  <Default Extension="config" ContentType="application/xml"/>
</Types>'''
    relations = '''<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>'''
    description = f"{OSM_CREDIT}. Elevation from {ELEVATION_CREDIT}."
    if boundary_credit:
        name, url = boundary_credit
        description += f" Municipal boundary from {name} ({url})."
    header = f'''<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
  <metadata name="Title">{escape(title)}</metadata>
  <metadata name="Description">{escape(description)}</metadata>
  <resources><basematerials id="1">
'''
    categories = [part for part in PARTS if part in meshes]
    object_ids = {category: i + 2 for i, category in enumerate(categories)}
    assembly = len(categories) + 2
    dx, dy = (300 - frame.width) / 2, (300 - frame.depth) / 2
    # Bambu Studio uses this part list for the Objects panel, even when the
    # geometry also carries standard 3MF names. Leave filament slots editable.
    settings = [f'<config><object id="{assembly}"><metadata key="name" value={quoteattr(title)}/>']
    for category, object_id in object_ids.items():
        settings.append(f'<part id="{object_id}" subtype="normal_part">'
                        f'<metadata key="name" value={quoteattr(PARTS[category])}/></part>')
    settings.append("</object></config>")

    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
    try:
        with ZipFile(temporary, "w", ZIP_DEFLATED, compresslevel=5) as archive:
            archive.writestr("[Content_Types].xml", content_types)
            archive.writestr("_rels/.rels", relations)
            archive.writestr("Metadata/model_settings.config", "\n".join(settings))
            with archive.open("3D/3dmodel.model", "w") as model:
                def write(text):
                    model.write(text.encode("utf-8"))

                write(header)
                for category in categories:
                    write(f'<base name={quoteattr(PARTS[category])} displaycolor="{colors[category]}FF"/>\n')
                write("</basematerials>\n")

                for index, category in enumerate(categories):
                    mesh = meshes[category]
                    write(f'<object id="{object_ids[category]}" type="model" name={quoteattr(PARTS[category])} '
                          f'pid="1" pindex="{index}"><mesh><vertices>\n')
                    for start in range(0, len(mesh.vertices), 8_192):
                        write("".join(f'<vertex x="{points[point][0]:.6f}" y="{points[point][1]:.6f}" '
                                      f'z="{heights[level, point]:.6f}"/>\n'
                                      for level, point in mesh.vertices[start:start + 8_192]))
                    write("</vertices><triangles>\n")
                    for start in range(0, len(mesh.triangles), 8_192):
                        write("".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>\n'
                                      for a, b, c in mesh.triangles[start:start + 8_192]))
                    write("</triangles></mesh></object>\n")

                write(f'<object id="{assembly}" type="model" name={quoteattr(title)}><components>\n')
                for object_id in object_ids.values():
                    write(f'<component objectid="{object_id}"/>\n')
                write(f'</components></object></resources><build><item objectid="{assembly}" '
                      f'transform="1 0 0 0 1 0 0 0 1 {dx:.6f} {dy:.6f} 0"/></build></model>')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_preview(path, frame, points, cells, heights, colors):
    scale = 1200 / max(frame.width, frame.depth)
    size = (max(2, round(frame.width * scale)), max(2, round(frame.depth * scale)))
    labels, terrain = Image.new("L", size, 255), Image.new("F", size)
    fill_label, fill_height = ImageDraw.Draw(labels), ImageDraw.Draw(terrain)
    for corners, category in cells:
        polygon = [(points[i][0] * scale, (frame.depth - points[i][1]) * scale) for i in corners]
        fill_label.polygon(polygon, fill=material(category))
        z = sum(heights[top_level(category), i] for i in corners) / len(corners)
        fill_height.polygon(polygon, fill=float(z))

    labels = np.asarray(labels)
    terrain = np.asarray(terrain)
    shaded = Image.fromarray(np.clip((terrain / 30) * 255, 0, 255).astype(np.uint8))
    shaded = np.asarray(shaded.filter(ImageFilter.GaussianBlur(radius=2 * scale)), dtype=float) * 30 / 255
    dy, dx = np.gradient(shaded, 1 / scale)
    light = np.clip((0.93 + 0.50 * dx + 0.60 * dy) / np.sqrt(1 + dx * dx + dy * dy), 0.55, 1.12)
    rgba = np.zeros((*size[::-1], 4), dtype=np.uint8)
    for category, color in colors.items():
        mask = labels == category
        rgb = np.array([int(color[i:i + 2], 16) for i in (1, 3, 5)])
        rgba[mask, :3] = np.clip(rgb * light[mask, None], 0, 255)
        rgba[mask, 3] = 255
    Image.fromarray(rgba).save(path)


def write_picker(path, image, title, frame, footprint, height, meshes, colors, args, boundary_credit=None):
    legend = "".join(f'<li><span style="--swatch:{colors[c]}"></span>{PARTS[c]}</li>' for c in PARTS if c in meshes)
    polygons = (footprint,) if isinstance(footprint, Polygon) else footprint.geoms
    rings = [[list(ring.coords) for ring in (polygon.exterior, *polygon.interiors)] for polygon in polygons]
    geometry = json.dumps({"lat": frame.latitude, "lon": frame.longitude, "latScale": frame.mm_per_latitude,
                           "lonScale": frame.mm_per_longitude, "width": frame.width, "depth": frame.depth,
                           "polygons": rings})
    command_json = json.dumps(args).replace("<", "\\u003c")
    credit = ""
    if boundary_credit:
        name, url = boundary_credit
        credit = f' Municipal boundary from <a href={quoteattr(url)}>{escape(name)}</a>.'
    html = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · Print preview</title>
<style>
*{{box-sizing:border-box}} body{{margin:0;background:#f3f1eb;color:#242b28;font:16px system-ui,sans-serif}}
main{{max-width:760px;margin:auto;padding:2rem 1.1rem}} h1{{font:normal clamp(2rem,6vw,3.1rem) Georgia,serif;margin:0}}
p{{margin:.65rem 0 1rem}} figure{{position:relative;margin:0;display:inline-block;max-width:100%;line-height:0}}
img{{width:auto;max-width:100%;max-height:70vh;cursor:crosshair;vertical-align:middle}}
#pin{{position:absolute;pointer-events:none;border:2px solid white;background:#232724;width:14px;height:14px;
border-radius:50%;transform:translate(-50%,-50%);box-shadow:0 0 0 1px #232724}}
ul{{display:flex;flex-wrap:wrap;gap:.65rem 1.3rem;padding:0;list-style:none}} li{{display:flex;align-items:center;gap:.45rem}}
li span{{width:1rem;height:1rem;background:var(--swatch);border:1px solid #242b2855;border-radius:50%}}
input{{width:min(100%,37rem);padding:.55rem;border:1px solid #777;border-radius:.2rem;font-size:1rem}}
footer{{margin-top:1.2rem;font-size:.85rem}} a{{color:inherit}}
</style></head><body><main>
<h1>{escape(title)}</h1><p>{frame.width:.2f} × {frame.depth:.2f} × {height:.2f} mm · {frame.coverage_km:.2f} km across · North up</p>
<p>Click the map to pick a home marker location. Copy the command into PowerShell.</p>
<figure><img id="map" src={quoteattr(quote(image.name))} alt="Color-coded terrain print preview"><span id="pin" hidden></span></figure>
<ul>{legend}</ul>
<input id="command" aria-label="PowerShell command with home coordinates" readonly placeholder="Pick a point on the map" size="65">
<footer>Map data © <a href="https://www.openstreetmap.org/copyright">OpenStreetMap contributors</a>.
Elevation from <a href="https://registry.opendata.aws/terrain-tiles/">Mapzen Terrain Tiles</a>.{credit}</footer>
<script>
const geo = {geometry};
const baseCommand = {command_json};
const map = document.querySelector('#map');
const pin = document.querySelector('#pin');
const command = document.querySelector('#command');
function insideRing(ring, x, y) {{
  let contains = false;
  for (let i = 0; i < ring.length - 1; i++) {{
    const [ax, ay] = ring[i];
    const [bx, by] = ring[i + 1];
    if ((ay > y) !== (by > y) && x < ax + (bx - ax) * (y - ay) / (by - ay)) contains = !contains;
  }}
  return contains;
}}
map.addEventListener('click', (event) => {{
  const box = map.getBoundingClientRect();
  const u = (event.clientX - box.left) / box.width;
  const v = (event.clientY - box.top) / box.height;
  const x = u * geo.width, y = (1 - v) * geo.depth;
  const inside = geo.polygons.some(([outer, ...holes]) =>
    insideRing(outer, x, y) && !holes.some(hole => insideRing(hole, x, y)));
  if (!inside) return;
  const lat = geo.lat + (y - geo.depth / 2) / geo.latScale;
  const lon = geo.lon + (x - geo.width / 2) / geo.lonScale;
  pin.style.left = `${{100 * u}}%`;
  pin.style.top = `${{100 * v}}%`;
  pin.hidden = false;
  command.value = `${{baseCommand}} --home=${{lat.toFixed(6)}},${{lon.toFixed(6)}}`;
  command.select();
}});
</script></main></body></html>'''
    atomic_write(path, html.encode("utf-8"))


def dimensions(meshes, points, heights):
    x, y, z = [], [], []
    for mesh in meshes.values():
        for level, point in mesh.vertices:
            x.append(points[point][0])
            y.append(points[point][1])
            z.append(heights[level, point])
    return max(x) - min(x), max(y) - min(y), float(max(z) - min(z))
