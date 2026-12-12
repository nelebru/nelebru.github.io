"""
Draw the link preview picture of the GPX page (assets/og/gpx-courses.png, 1200 x 630, the
size messengers and social networks show): the courses around Lübeck on top of each other,
in the colours of the site, with a title beside them. gpx.html names it in its front
matter (image:), which jekyll-seo-tag turns into the Open Graph and Twitter tags.

Rerun after adding courses (after create_map/gpx_overview.py, whose lines it draws).

requires: Pillow (install via pip)
"""
import json
import math
import os

from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINES = os.path.join(REPO_ROOT, "assets", "data", "gpx_overview.json")
COURSES = os.path.join(REPO_ROOT, "assets", "data", "gpx_courses.json")
FONTS = os.path.join(REPO_ROOT, "libs", "external", "raleway")
OUTPUT = os.path.join(REPO_ROOT, "assets", "og", "gpx-courses.png")

W, H = 1200, 630
SCALE = 2                       # drawn twice the size, then scaled down: smooth lines
PLACES = {"Luebeck", "Stockelsdorf"}  # the courses on the picture (the Lübeck area)
BG = (255, 255, 255)
INK = (62, 46, 87)              # the site's dark violet text
MUTED = (119, 119, 119)
ROAD = (138, 43, 226)           # blueviolet, like the road courses on the overview map
GRAVEL = (194, 124, 78)         # --route-gravel


def course_id(file):
    return os.path.splitext(os.path.basename(file.replace("\\", "/")))[0]


def mercator(lat, lon):
    return lon, math.degrees(math.log(math.tan(math.pi / 4 + math.radians(lat) / 2)))


def main():
    with open(LINES, encoding="utf-8") as f:
        lines = json.load(f)
    with open(COURSES, encoding="utf-8") as f:
        courses = json.load(f)

    shown = [(lines[course_id(c["file"])], (c.get("surface") or "").strip().lower() == "gravel")
             for c in courses
             if c.get("location") in PLACES and course_id(c["file"]) in lines]
    if not shown:
        raise SystemExit("No courses to draw")

    # the map on the right, square-ish, fitted to the courses
    box = (560 * SCALE, 40 * SCALE, (W - 40) * SCALE, (H - 40) * SCALE)
    pts = [mercator(lat, lon) for pts, _ in shown for lat, lon in pts]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    span = max(max(xs) - min(xs), max(ys) - min(ys))
    size = min(box[2] - box[0], box[3] - box[1])
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    mx, my = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2

    def to_px(lat, lon):
        x, y = mercator(lat, lon)
        return cx + (x - mx) / span * size, cy - (y - my) / span * size

    img = Image.new("RGB", (W * SCALE, H * SCALE), BG)
    # every course pale on its own layer, so where they overlap the colour builds up
    for points, gravel in shown:
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        colour = GRAVEL if gravel else ROAD
        ImageDraw.Draw(layer).line([to_px(lat, lon) for lat, lon in points],
                                   fill=colour + (70,), width=3 * SCALE, joint="curve")
        img.paste(layer, (0, 0), layer)

    draw = ImageDraw.Draw(img)
    font = lambda name, px: ImageFont.truetype(os.path.join(FONTS, name), px * SCALE)
    x = 64 * SCALE
    draw.text((x, 170 * SCALE), "Cycling courses", font=font("Raleway-SemiBold.ttf", 62), fill=INK)
    draw.text((x, 248 * SCALE), "around Lübeck and Schleswig", font=font("Raleway-Regular.ttf", 34), fill=INK)
    draw.text((x, 330 * SCALE), f"{len(courses)} courses with surfaces, climbs",
              font=font("Raleway-Light.ttf", 26), fill=MUTED)
    draw.text((x, 364 * SCALE), "and GPX downloads", font=font("Raleway-Light.ttf", 26), fill=MUTED)
    draw.rectangle((x, 140 * SCALE, x + 70 * SCALE, 146 * SCALE), fill=ROAD)

    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    img.resize((W, H), Image.LANCZOS).save(OUTPUT, optimize=True)
    print(f"Saved {OUTPUT} ({len(shown)} courses drawn)")


if __name__ == "__main__":
    main()
