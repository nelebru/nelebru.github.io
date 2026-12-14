"""Background map of the world map ("Visited streets") on the GPX page: water, rivers, borders
and place names as one small GeoJSON file (assets/data/basemap.json) that the page draws
itself, so nothing is loaded from another server until the visitor switches OpenStreetMap on.

Three levels of detail, each only where the finer one is missing:
  - the world: Natural Earth 1:110m (sea, big lakes, borders)
  - around the routes: Natural Earth 1:10m in every 1° cell with routes, trips or courses
    (plus MARGIN around them): sea, lakes, rivers, borders, place names
  - detail boxes (the home region by default): OpenStreetMap via Overpass: the real
    coastline, named lakes and rivers bigger than MIN_LAKE_KM2, and towns

The sea in the detail boxes is built from OSM's coastline (land on its left), cut at the box.
Natural Earth is public domain; the OSM part is ODbL, so the page credits OpenStreetMap
while the background is shown (the "attribution" in the file), and the file says it is
shared under the ODbL (its "license").

Downloads are cached in DATA_DIR/tmp/basemap (DATA_DIR from .env, as update_routes.py);
--refresh fetches them again. Rerun after trips to new places.

    python create_map/basemap.py
    python create_map/basemap.py --detail 55.9,12.3,56.2,12.8   # one more detail box (S,W,N,E)
    python create_map/basemap.py --no-osm                       # Natural Earth only

requires: shapely 2, requests, python-dotenv (the website conda env)
"""
import argparse
import hashlib
import json
import math
import os
import time
from collections import Counter
from pathlib import Path

import requests
import shapely
from dotenv import load_dotenv
from shapely.geometry import LineString, Point, Polygon, box, mapping, shape
from shapely.ops import linemerge, polygonize, unary_union

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
load_dotenv(HERE / ".env")
DATA_DIR = Path(os.getenv("DATA_DIR", HERE / "data"))
CACHE = DATA_DIR / "tmp" / "basemap"
DATA = REPO_ROOT / "assets" / "data"
OUTPUT = DATA / "basemap.json"

NE_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/{}.geojson"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
HEADERS = {"User-Agent": "gpx-page-basemap/1.0 (static website build script)"}

# the home region: Hamburg, Lübeck, Schleswig and the Schlei, Kiel, Fehmarn (S, W, N, E)
HOME_BOX = (53.35, 9.25, 54.95, 11.45)

MIN_POINTS = 10      # a 1° cell counts as visited from this many route points
MARGIN = 1.0         # degrees of 1:10m detail around every visited cell
MIN_LAKE_KM2 = 0.2   # smaller OSM lakes are left out
MIN_RIVER_KM = 3     # shorter OSM rivers too; up to LONG_RIVER_KM they show from zoom 11
LONG_RIVER_KM = 15
# simplification (degrees) and the grid the coordinates are rounded to, per level
WORLD = dict(tolerance=0.05, grid=0.01)
REGION = dict(tolerance=0.002, grid=0.001)
DETAIL = dict(tolerance=0.0004, grid=0.0001)
DETAIL_RIVERS = dict(tolerance=0.0006, grid=0.0001)
ATTRIBUTION = ('Background: <a href="https://www.naturalearthdata.com/" target="_blank" '
               'rel="noopener">Natural Earth</a>')
# the file is a database made partly from OpenStreetMap data, so it is shared under the ODbL
LICENSE = ("Contains OpenStreetMap data, available under the Open Database License (ODbL) "
           "https://opendatacommons.org/licenses/odbl/ (c) OpenStreetMap contributors; "
           "Natural Earth data is in the public domain https://www.naturalearthdata.com/")
OSM_ATTRIBUTION = ('&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" '
                   'rel="noopener">OpenStreetMap</a> contributors')


# ---------- downloads (cached) ----------

def cached(name, fetch, refresh):
    path = CACHE / name
    if path.exists() and not refresh:
        return json.loads(path.read_text(encoding="utf-8"))
    CACHE.mkdir(parents=True, exist_ok=True)
    data = fetch()
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def natural_earth(name, refresh):
    def fetch():
        print(f"  downloading {name}")
        resp = requests.get(NE_URL.format(name), headers=HEADERS, timeout=300)
        resp.raise_for_status()
        return resp.json()
    data = cached(f"{name}.geojson", fetch, refresh)
    return [(shape(f["geometry"]), f.get("properties") or {})
            for f in data["features"] if f.get("geometry")]


def overpass(query, refresh):
    key = hashlib.sha1(query.encode()).hexdigest()[:12]

    def fetch():
        print("  asking Overpass (this can take a minute)")
        for attempt in range(3):
            resp = requests.post(OVERPASS_URL, data={"data": query}, headers=HEADERS, timeout=400)
            if resp.status_code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(30)
                continue
            resp.raise_for_status()
            return resp.json()
    return cached(f"overpass_{key}.json", fetch, refresh)["elements"]


# ---------- where the routes are ----------

def visited_points():
    """(lon, lat) of every route, trip and course point the page draws."""
    with open(DATA / "all_routes.geojson", encoding="utf-8") as f:
        for feature in json.load(f)["features"]:
            geom = feature["geometry"]
            lines = geom["coordinates"] if geom["type"] == "MultiLineString" else [geom["coordinates"]]
            for line in lines:
                yield from ((p[0], p[1]) for p in line)
    for name in ("trips.json", "gpx_overview.json"):
        path = DATA / name
        if not path.exists():
            continue
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        lines = ([l for trip in data for l in trip.get("lines", [])] if isinstance(data, list)
                 else data.values())
        for line in lines:
            yield from ((p[1], p[0]) for p in line)  # these are [lat, lon]


def area_of_interest():
    cells = Counter((math.floor(lon), math.floor(lat)) for lon, lat in visited_points())
    boxes = [box(x - MARGIN, y - MARGIN, x + 1 + MARGIN, y + 1 + MARGIN)
             for (x, y), n in cells.items() if n >= MIN_POINTS]
    return unary_union(boxes)


# ---------- geometry helpers ----------

def prepare(geom, level):
    """simplified and rounded to the level's grid; None when nothing is left"""
    if geom is None or geom.is_empty:
        return None
    geom = geom.simplify(level["tolerance"], preserve_topology=True)
    geom = shapely.set_precision(geom, level["grid"])
    return None if geom.is_empty else geom


def polygons_only(geom):
    parts = getattr(geom, "geoms", [geom])
    polys = [p for p in parts if isinstance(p, Polygon) and not p.is_empty]
    return unary_union(polys) if polys else None


def lines_only(geom):
    parts = getattr(geom, "geoms", [geom])
    lines = [l for l in parts if l.geom_type in ("LineString", "MultiLineString") and not l.is_empty]
    return unary_union(lines) if lines else None


def km2(geom):
    lat = geom.centroid.y
    return geom.area * 111.32 ** 2 * math.cos(math.radians(lat))


def clip(items, area):
    for geom, props in items:
        if geom.intersects(area):
            part = geom.intersection(area)
            if not part.is_empty:
                yield part, props


# ---------- OpenStreetMap detail ----------

def osm_box(s, w, n, e):
    return f"{s},{w},{n},{e}"


def way_line(element):
    return [(p["lon"], p["lat"]) for p in element.get("geometry", [])]


def osm_sea(bounds, refresh):
    """the sea inside the box: the box cut along the coastline, each piece on the coastline's
    right (OSM draws coastlines with the land on the left) is sea"""
    s, w, n, e = bounds
    ways = overpass(f'[out:json][timeout:300];way["natural"="coastline"]({osm_box(*bounds)});out geom;',
                    refresh)
    coast = [LineString(pts) for pts in map(way_line, ways) if len(pts) > 1]
    if not coast:
        return None
    frame = box(w, s, e, n)
    noded = unary_union([c.intersection(frame) for c in coast] + [frame.exterior])
    segments = [LineString(c.coords[i:i + 2]) for c in coast for i in range(len(c.coords) - 1)]
    tree = shapely.STRtree(segments)
    sea = []
    for face in polygonize(noded):
        point = face.representative_point()
        (x1, y1), (x2, y2) = segments[tree.nearest(point)].coords
        if (x2 - x1) * (point.y - y1) - (y2 - y1) * (point.x - x1) < 0:  # right of the coast
            sea.append(face)
    return unary_union(sea) if sea else None


def osm_lakes(bounds, refresh):
    """named lakes and river areas, as polygons (multipolygon relations put together)"""
    b = osm_box(*bounds)
    elements = overpass(f'[out:json][timeout:300];('
                        f'way["natural"="water"]["name"]({b});'
                        f'relation["natural"="water"]["name"]({b});'
                        f'way["waterway"="riverbank"]({b});'
                        f');out geom;', refresh)
    lakes = []
    for el in elements:
        if el["type"] == "way":
            pts = way_line(el)
            if len(pts) >= 4 and pts[0] == pts[-1]:
                lakes.append(Polygon(pts))
        elif el["type"] == "relation":
            rings = {"outer": [], "inner": []}
            for m in el.get("members", []):
                if m.get("type") == "way" and m.get("geometry"):
                    rings["inner" if m.get("role") == "inner" else "outer"].append(LineString(way_line(m)))
            outer = unary_union(list(polygonize(linemerge(rings["outer"])))) if rings["outer"] else None
            if outer is None or outer.is_empty:
                continue
            if rings["inner"]:
                inner = unary_union(list(polygonize(linemerge(rings["inner"]))))
                outer = outer.difference(inner)
            lakes.append(outer)
    lakes = [l.buffer(0) for l in lakes]
    return unary_union([l for l in lakes if not l.is_empty and km2(l) >= MIN_LAKE_KM2]) or None


def osm_rivers(bounds, refresh):
    b = osm_box(*bounds)
    elements = overpass(f'[out:json][timeout:300];'
                        f'way["waterway"~"^(river|canal)$"]["name"]({b});out geom;', refresh)
    # the ways of one river put together by name, so its whole length decides
    by_name = {}
    for el in elements:
        pts = way_line(el)
        if len(pts) > 1:
            tags = el.get("tags", {})
            by_name.setdefault((tags.get("waterway"), tags["name"]), []).append(LineString(pts))
    by_zoom = {}
    for (kind, _), lines in by_name.items():
        river = linemerge(lines)
        km = river.length * 111.32 * math.cos(math.radians(river.centroid.y))
        if km < MIN_RIVER_KM:
            continue
        minzoom = 9 if kind == "river" and km >= LONG_RIVER_KM else 11
        by_zoom.setdefault(minzoom, []).append(river)
    return {minzoom: unary_union(lines) for minzoom, lines in by_zoom.items()}


def osm_places(bounds, refresh):
    b = osm_box(*bounds)
    elements = overpass(f'[out:json][timeout:120];node["place"~"^(city|town)$"]({b});out;', refresh)
    return [(Point(el["lon"], el["lat"]), el["tags"].get("name"), el["tags"]["place"])
            for el in elements if el.get("tags", {}).get("name")]


# ---------- the file ----------

def feature(layer, geom, **props):
    return {"type": "Feature", "properties": {"layer": layer, **props}, "geometry": mapping(geom)}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--detail", action="append", default=[], metavar="S,W,N,E",
                        help="another box with OpenStreetMap detail (the home region is always one)")
    parser.add_argument("--no-osm", action="store_true", help="Natural Earth only, no Overpass")
    parser.add_argument("--refresh", action="store_true", help="download everything again")
    args = parser.parse_args()

    detail_boxes = [] if args.no_osm else [HOME_BOX] + [
        tuple(float(v) for v in d.split(",")) for d in args.detail]
    detail_area = unary_union([box(w, s, e, n) for s, w, n, e in detail_boxes]) if detail_boxes else None

    print("Natural Earth")
    aoi = area_of_interest()
    region = aoi.difference(detail_area) if detail_area else aoi
    features = []

    # sea and lakes: coarse outside the visited cells, 1:10m in them, OSM in the detail boxes
    world_water = unary_union([g for g, _ in natural_earth("ne_110m_ocean", args.refresh)]
                              + [g for g, _ in natural_earth("ne_110m_lakes", args.refresh)])
    world_water = prepare(polygons_only(world_water.difference(aoi)), WORLD)
    region_water = [g for g, _ in clip(natural_earth("ne_10m_ocean", args.refresh), region)]
    for name in ("ne_10m_lakes", "ne_10m_lakes_europe"):
        region_water += [g for g, _ in clip(natural_earth(name, args.refresh), region)]
    region_water = prepare(polygons_only(unary_union(region_water)), REGION)
    for geom in (world_water, region_water):
        if geom:
            features.append(feature("water", geom))

    # rivers, by the zoom from which Natural Earth shows them
    rivers = {}
    for name in ("ne_10m_rivers_lake_centerlines", "ne_10m_rivers_europe"):
        for geom, props in clip(natural_earth(name, args.refresh), region):
            minzoom = max(5, math.ceil(props.get("min_zoom") or 6))
            rivers.setdefault(minzoom, []).append(geom)
    for minzoom, lines in sorted(rivers.items()):
        geom = prepare(lines_only(unary_union(lines)), REGION)
        if geom:
            features.append(feature("river", geom, minzoom=minzoom))

    # borders: coarse everywhere outside the visited cells, 1:10m in them
    world_borders = unary_union([g for g, _ in natural_earth("ne_110m_admin_0_boundary_lines_land", args.refresh)])
    region_borders = unary_union([g for g, _ in clip(natural_earth("ne_10m_admin_0_boundary_lines_land", args.refresh), aoi)])
    for geom, level in ((world_borders.difference(aoi), WORLD), (region_borders, REGION)):
        geom = prepare(lines_only(geom), level)
        if geom:
            features.append(feature("border", geom))

    # place names in the visited cells, from Natural Earth's own zoom
    places = []
    for geom, props in clip(natural_earth("ne_10m_populated_places_simple", args.refresh), aoi):
        minzoom = math.ceil(props.get("min_zoom") or props.get("scalerank") or 8)
        if props.get("name") and minzoom <= 10:
            places.append((geom, props["name"], max(minzoom, 4)))

    if detail_boxes:
        print("OpenStreetMap")
        for bounds in detail_boxes:
            water = [w for w in (osm_sea(bounds, args.refresh), osm_lakes(bounds, args.refresh)) if w]
            if water:
                frame = box(bounds[1], bounds[0], bounds[3], bounds[2])
                geom = prepare(polygons_only(unary_union(water).intersection(frame)), DETAIL)
                if geom:
                    features.append(feature("water", geom))
            for minzoom, lines in osm_rivers(bounds, args.refresh).items():
                geom = prepare(lines_only(lines), DETAIL_RIVERS)
                if geom:
                    features.append(feature("river", geom, minzoom=minzoom))
            for point, name, kind in osm_places(bounds, args.refresh):
                # Natural Earth may know the place already (a few km off)
                if not any(n == name and p.distance(point) < 0.1 for p, n, _ in places):
                    places.append((point, name, 8 if kind == "city" else 10))

    for point, name, minzoom in places:
        point = shapely.set_precision(point, REGION["grid"])
        features.append(feature("place", point, name=name, minzoom=minzoom))

    attribution = ATTRIBUTION + (", " + OSM_ATTRIBUTION if detail_boxes else "")
    out = {"type": "FeatureCollection", "attribution": attribution, "features": features}
    if detail_boxes:
        out = {"type": "FeatureCollection", "license": LICENSE, "attribution": attribution,
               "features": features}
    OUTPUT.write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    kinds = Counter(f["properties"]["layer"] for f in features)
    print(f"Saved {OUTPUT} ({OUTPUT.stat().st_size / 1024:.0f} KB; "
          + ", ".join(f"{n} {k}" for k, n in kinds.items()) + ")")


if __name__ == "__main__":
    main()
