# Relief Map Generator

Make a multicolor terrain relief from OpenStreetMap features and Mapzen elevation tiles. The South Orange model shown here follows the municipal outline and measures **270 × 195.97 × 23.10 mm**, with a **4 mm minimum base**.

| Theory | Reality |
| --- | --- |
| ![Rendered South Orange terrain map](docs/images/south-orange-render.png) | ![Finished South Orange map on the printer bed](docs/images/south-orange-print.png) |

Inspired for Hanukkah by [Hannah](https://www.southorange.org/1056/Councilwoman-Hannah-Zollman)'s love for her community.

## Quick start by municipality

After installing the Python dependencies below, run `python start_map.py`. Enter a municipality with its state or country and choose a match if prompted. Enter a home street address or press Enter to skip it. The starter finds the OpenStreetMap boundary and runs the exporter to write a 3MF and preview under `output/`.

```powershell
python start_map.py 'Madison, New Jersey' --size-mm 270x270 --no-buildings
```

The address prompt and `--address` send the address to Photon. For U.S. addresses with no OpenStreetMap match, the U.S. Census Geocoder can supply an approximate street location. The starter adds a 1 mm inlaid dot and keeps the address and marker coordinates out of its lookup cache. Git ignores the default output directory. If address coverage is missing, run the starter with the address blank and use the local preview picker. [Photon API documentation](https://github.com/komoot/photon/blob/master/docs/api-v1.md) · [U.S. Census Geocoder](https://www.census.gov/data/developers/data-sets/Geocoding-services.html)

## Generate a model

From this directory in PowerShell, with Python 3.11 or later:

```powershell
python -m pip install -r requirements.txt
python relief_map.py
```

The model goes to `output/south-orange-municipal.3mf`. The accompanying `south-orange-municipal.preview.html` shows the outline and color regions. Open it locally, click where you want the home marker, then run the command displayed below the map. You can also supply coordinates directly with `--home=LAT,LON`. The marker is a separately assignable part. Marker coordinates are used locally, and Git ignores the `output/` directory. The data providers receive the map crop or tile coordinates.

In **Bambu Studio**, select your H2D profile and import the `.3mf`. In **Prepare → Objects**, expand the assembly and assign filaments to **Land and base**, **Streets**, **Water**, **Green spaces**, **Buildings**, and **Home** when present. For a four-color print, assign Buildings to the Land and base filament and Home to the Streets filament. Keep the assembly together so it stays aligned. Check the sliced preview for small features, and leave room for any brim or prime tower when choosing the footprint.

## Adjust the design

```powershell
python relief_map.py --size-mm 270x270 --detail-mm 0.75 --output output/south-orange-municipal-270mm.3mf
python relief_map.py --shape rectangle --no-buildings
python relief_map.py --shape ellipse --size-mm 200x200 --max-height-mm 20 --no-buildings --offline --output output/south-orange-round.3mf
python relief_map.py --center=40.7440,-74.3240 --title 'Short Hills' --size-mm 240x180 --shape hexagon --coverage-km 4 --output output/short-hills.3mf
```

| Option | Effect |
| --- | --- |
| `--shape` | Choose `municipal`, `rectangle`, `ellipse`, or `hexagon`. Equal ellipse dimensions make a circle. |
| `--boundary` | Use another town's WGS84 GeoJSON Polygon or MultiPolygon. A single Feature or single-feature FeatureCollection also works. |
| `--size-mm` | Set the maximum width and depth, up to 300 mm each. A municipal outline scales proportionally to fit. |
| `--center` and `--coverage-km` | Set the center and geographic width for a regular crop. The physical aspect ratio determines geographic depth. |
| `--base-mm` and `--max-height-mm` | Set the minimum solid base and the total height ceiling, including the marker. Elevation is scaled to the available relief. |
| `--detail-mm` and `--road-scale` | Adjust the surface sampling interval and the width of streets rendered in the print. |
| `--no-buildings` | Omit the raised Buildings part. |
| `--land-color`, `--streets-color`, `--water-color`, `--green-color`, `--buildings-color`, `--home-color` | Set preview and 3MF display colors. Use quoted hex colors such as `'#337EAC'`. Assign the actual filament slots in the slicer. |
| `--home-icon` | Choose a raised `house` or a flush `heart` or `dot` inlay. The house defaults to the streets color and both inlays default to deep red. |
| `--home-size-mm` | Set the icon height or dot diameter. The default is 7 mm for the house and heart and 0.8 mm for the dot. |

The first run for a crop downloads public geographic data. Rerun with `--offline` after caching a crop. If a public Overpass server is unavailable, `--osm-json` accepts a local Overpass JSON export made with `out geom`. Include building ways and building multipolygons in that export to generate roofs. Run `python relief_map.py --help` for all options.

The generator uses mapped streets, inland water, parks, forests, and other tagged green spaces. Coverage depends on the source data. Street, water, and green-space colors are modeled as 0.8 mm deep surface volumes with a continuous terrain base underneath. Street widths are adjusted for printing.

Buildings use [OpenStreetMap footprints](https://wiki.openstreetmap.org/wiki/Simple_3D_buildings) and flat roofs. The exporter uses mapped heights or floor counts where available and estimates the remaining heights. It omits footprints below the print detail threshold and leaves room for the home marker. Building heights count toward the total height limit.

Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). Elevation comes from [Mapzen Terrain Tiles](https://registry.opendata.aws/terrain-tiles/), with [source attribution](https://github.com/tilezen/joerd/blob/master/docs/attribution.md). The South Orange boundary comes from the [New Jersey Office of GIS](https://www.nj.gov/njgin/edata/boundaries/).
