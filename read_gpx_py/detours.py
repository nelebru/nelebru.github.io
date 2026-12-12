"""
Detours to the stops near a course: for every course and every stop (cafés and so on, in
_data/course_stops.yaml) that lies off the course but close to it, ask Valhalla for the
shortest bike route from the course to the stop. Ridden out and back, so the detour leaves
and rejoins the course at the same point. Saved as assets/data/gpx_detours.json, which
gpx.html draws as dashed lines and builds into the "GPX with detour" downloads.

  - a stop within STOP_RADIUS_M of a course is on it already: no detour (the page shows it)
  - farther than MAX_STRAIGHT_M as the crow flies: not tried
  - a route longer than MAX_DETOUR_KM one way: left out
  - every pass of the course near the stop is tried (a course can pass it more than once);
    the shortest route wins
  - "detours" > "skip" in _data/corrections.json leaves out detours that route badly

Courses and stops already in the output are skipped (the server is meant for light use),
unless the stop has moved or --overwrite is given; detours to stops that are gone, or
skipped in the corrections, are removed. Rerun after adding courses or stops.

requires: gpxpy, requests, pyyaml (install via pip)
"""
import argparse
import json
import os
import time

import requests
import yaml

from surfaces import REPO_ROOT, USER_AGENT, REQUEST_PAUSE_S, haversine, read_points, downsample

ROUTE_URL = "https://valhalla1.openstreetmap.de/route"
STOPS_FILE = os.path.join(REPO_ROOT, "_data", "course_stops.yaml")
CORRECTIONS_FILE = os.path.join(REPO_ROOT, "_data", "corrections.json")
COURSES_FILE = os.path.join(REPO_ROOT, "assets", "data", "gpx_courses.json")

STOP_RADIUS_M = 300     # as STOP_RADIUS_M in gpx.html: closer, the stop counts as on the course
MAX_STRAIGHT_M = 2000   # farther than this from the course (straight line), no detour is tried
MAX_DETOUR_KM = 2.0     # longest detour, one way by road
MAX_TRIES = 3           # passes of the course near the stop to route from, nearest first


def parse_args():
    parser = argparse.ArgumentParser(description="Route out-and-back detours from the courses to nearby stops.")
    parser.add_argument("--output", default=os.path.join(REPO_ROOT, "assets", "data", "gpx_detours.json"),
                        help="Output JSON file")
    parser.add_argument("--overwrite", action="store_true", help="Route every detour again")
    return parser.parse_args()


def course_id(file):
    return os.path.splitext(os.path.basename(file.replace("\\", "/")))[0]


def decode_polyline6(shape):
    """Valhalla's encoded shape (precision 6) as [(lat, lon), ...]."""
    points, index, lat, lon = [], 0, 0, 0
    while index < len(shape):
        for which in (0, 1):
            result, shift = 0, 0
            while True:
                b = ord(shape[index]) - 63
                index += 1
                result |= (b & 0x1F) << shift
                shift += 5
                if b < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if which == 0:
                lat += delta
            else:
                lon += delta
        points.append((lat / 1e6, lon / 1e6))
    return points


def route(start, stop):
    """Shortest road-bike route from start to stop: (km, points), or None."""
    body = {
        "locations": [{"lat": start[0], "lon": start[1]}, {"lat": stop[0], "lon": stop[1]}],
        "costing": "bicycle",
        "costing_options": {"bicycle": {"bicycle_type": "Road"}},
        "units": "kilometers",
    }
    resp = requests.post(ROUTE_URL, json=body, timeout=60, headers={"User-Agent": USER_AGENT})
    time.sleep(REQUEST_PAUSE_S)
    if resp.status_code == 400:
        return None  # no route between the two (e.g. a point off the road network)
    resp.raise_for_status()
    trip = resp.json()["trip"]
    return trip["summary"]["length"], decode_polyline6(trip["legs"][0]["shape"])


def passes_near(kept, stop):
    """The course's closest point to the stop on each pass that comes within MAX_STRAIGHT_M:
    [(distance_m, index)], nearest first, and the overall nearest distance."""
    dist = [haversine(p, stop) for p in kept]
    passes, current = [], None
    for i, d in enumerate(dist):
        if d <= MAX_STRAIGHT_M:
            # within reach: this pass's closest point so far
            if current is None or d < current[0]:
                current = (d, i)
        elif current is not None:
            passes.append(current)
            current = None
    if current is not None:
        passes.append(current)
    return sorted(passes), min(dist)


def load_stops():
    with open(STOPS_FILE, encoding="utf-8") as f:
        return (yaml.safe_load(f) or {}).get("stops") or []


def load_skips():
    if not os.path.exists(CORRECTIONS_FILE):
        return set()
    with open(CORRECTIONS_FILE, encoding="utf-8") as f:
        skips = json.load(f).get("detours", {}).get("skip", [])
    return {(s["course"], s["stop"]) for s in skips}


def main(args):
    results = {}
    if os.path.exists(args.output) and not args.overwrite:
        with open(args.output, encoding="utf-8") as f:
            results = json.load(f)

    stops = load_stops()
    skips = load_skips()
    with open(COURSES_FILE, encoding="utf-8") as f:
        courses = json.load(f)

    out = {}
    for course in courses:
        cid = course_id(course["file"])
        gpx_path = os.path.join(REPO_ROOT, "assets", "gpx", cid + ".gpx")
        if not os.path.exists(gpx_path):
            continue
        kept, dists = downsample(read_points(gpx_path))
        total = dists[-1]
        known = {d["stop"]: d for d in results.get(cid, [])}
        detours = []

        for stop in stops:
            at = (stop["lat"], stop["lon"])
            if (cid, stop["name"]) in skips:
                continue
            passes, nearest = passes_near(kept, at)
            if nearest <= STOP_RADIUS_M or not passes:
                continue  # on the course already, or too far
            old = known.get(stop["name"])
            if old and old.get("stop_at") == [stop["lat"], stop["lon"]]:
                detours.append(old)  # routed before, the stop hasn't moved
                continue

            print(f"{course['name']} -> {stop['name']} ({nearest:.0f} m away)")
            best = None
            for _, i in passes[:MAX_TRIES]:
                try:
                    found = route(kept[i], at)
                except Exception as e:
                    print(f"  routing failed: {e}")
                    continue
                if found and (best is None or found[0] < best[0]):
                    best = (found[0], found[1], i)
            if best is None or best[0] > MAX_DETOUR_KM:
                print(f"  no detour: {'too long, ' + format(best[0], '.2f') + ' km' if best else 'no route'}")
                continue
            km, points, i = best
            print(f"  {km:.2f} km one way, from km {dists[i] / 1000:.1f}")
            detours.append({
                "stop": stop["name"],
                "stop_at": [stop["lat"], stop["lon"]],
                # where it leaves the course, as a fraction of its length (as the surfaces:
                # the site measures the track slightly differently)
                "at": round(dists[i] / total, 5),
                "one_way_km": round(km, 2),
                # from the course to the stop
                "points": [[round(lat, 5), round(lon, 5)] for lat, lon in [kept[i]] + points],
            })

        if detours:
            out[cid] = sorted(detours, key=lambda d: d["at"])

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(out.items())), f, ensure_ascii=False, indent=1)
    count = sum(len(d) for d in out.values())
    print(f"\nDone. {count} detours on {len(out)} courses in {args.output}")


if __name__ == "__main__":
    main(parse_args())
