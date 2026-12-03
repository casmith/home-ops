#!/usr/bin/env python3
"""Floor plans for the Home Assistant Cleaning view.

Room outlines were traced over photos of the house blueprints (1600x900 px
photo space; px_per_ft from dimensions written on the drawings), so treat
sizes as approximate. Robot rooms use the Shark app's room names.

    python3 scripts/floorplans.py            # write the SVGs
    python3 scripts/floorplans.py --card ground   # print the picture-elements card

SVGs land in kubernetes/apps/default/home-assistant/app/www/floorplans/ and
are served by HA at /local/floorplans/. Bump VERSION after changing them so
browsers don't keep a cached copy.
"""
import os
import sys

VERSION = 1
OUT = os.path.join(os.path.dirname(__file__), "..", "kubernetes", "apps", "default",
                   "home-assistant", "app", "www", "floorplans")


def R(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


# (name, slug or None for non-robot spaces, polygon)
FLOORS = {
    "ground": dict(
        robot="thewolf", view=(240, 70, 1060, 840),
        rooms=[
            ("Laundry Room", "laundry_room", R(275, 85, 432, 240)),
            ("Breakfast Room", "breakfast_room", [(262, 262), (432, 262), (432, 240), (512, 240), (512, 345), (500, 345), (500, 460), (262, 460)]),
            ("Kitchen", "kitchen", [(262, 460), (455, 460), (455, 530), (490, 530), (490, 752), (318, 752), (262, 700)]),
            ("Dining Room", "dining_room", R(490, 540, 785, 800)),
            ("Den", "den", [(512, 195), (1030, 195), (1030, 495), (785, 495), (785, 540), (590, 540), (590, 460), (600, 460), (600, 345), (512, 345)]),
            ("Foyer", "foyer", [(785, 495), (895, 495), (895, 720), (965, 720), (965, 820), (785, 820)]),
            ("Master Bedroom", "master_bedroom", R(965, 500, 1280, 810)),
            ("Master Bathroom", "master_bathroom", [(1030, 185), (1140, 185), (1140, 285), (1175, 285), (1175, 400), (1145, 400), (1145, 500), (1030, 500)]),
            ("Powder", None, R(432, 85, 512, 200)),
            ("", None, R(432, 200, 512, 240)),
            ("Bar", None, R(500, 345, 600, 460)),
            ("Pantry", None, R(455, 460, 590, 530)),
            ("", None, R(895, 495, 965, 560)),
            ("Stairs", None, R(895, 560, 965, 720)),
            ("Closet", None, R(1140, 185, 1280, 285)),
            ("Tub", None, R(1175, 285, 1280, 400)),
            ("Closet", None, R(1145, 400, 1280, 500)),
            ("Entry", None, R(765, 820, 990, 890)),
            ("", None, R(760, 160, 870, 195)),  # hearth
        ]),
    "upper": dict(
        robot="vladtheinhaler", view=(370, 95, 1005, 810),
        rooms=[
            ("Henry Bedroom", "henry_bedroom", R(525, 135, 780, 390)),
            ("Bathroom", "bathroom", R(780, 145, 1015, 390)),
            ("Elizabeth Bedroom", "elizabeth_bedroom", R(1015, 145, 1355, 390)),
            ("Office", "office", R(1015, 470, 1360, 780)),
            ("Playroom", "playroom", [(500, 390), (730, 390), (730, 465), (825, 465), (825, 700), (1015, 700), (1015, 780), (500, 780)]),
            ("Hall", None, R(730, 390, 1095, 465)),
            ("Stairs", None, R(825, 465, 1015, 700)),
            ("Closet", None, R(385, 385, 520, 500)),
            ("", None, R(1095, 390, 1230, 470)),
            ("", None, R(1230, 390, 1360, 470)),
            ("Balcony", None, R(790, 785, 1035, 895)),
            ("", None, R(800, 108, 885, 135)),  # chimney
        ]),
}

PALETTE = ["#4C9F8A", "#D9894A", "#6E7FC4", "#C4607A", "#8FA64B", "#B48A3C", "#5BA3C9", "#9C6BB5"]
HIGHLIGHT = "#03A9F4"


def centroid(p):
    a = cx = cy = 0.0
    for (x0, y0), (x1, y1) in zip(p, p[1:] + p[:1]):
        c = x0 * y1 - x1 * y0
        a += c
        cx += (x0 + x1) * c
        cy += (y0 + y1) * c
    a /= 2
    return cx / (6 * a), cy / (6 * a)


def area(p):
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(p, p[1:] + p[:1]))) / 2


def pts(p):
    return " ".join(f"{x},{y}" for x, y in p)


def svg_open(view):
    vx, vy, vw, vh = view
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vx} {vy} {vw} {vh}" width="{vw}" height="{vh}">'


def background(floor):
    """Walls, room fills and names. Mid-tone colours on a transparent
    background so it reads on both light and dark HA themes."""
    f = FLOORS[floor]
    o = [svg_open(f["view"]),
         '<defs><pattern id="h" width="9" height="9" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
         '<line x1="0" y1="0" x2="0" y2="9" stroke="#8a959a" stroke-opacity=".45" stroke-width="2"/></pattern></defs>',
         '<style>text{font-family:Roboto,system-ui,sans-serif;text-anchor:middle;paint-order:stroke;stroke:#1c2225;stroke-opacity:.75;fill:#fff}'
         '.n{font-size:21px;font-weight:600;stroke-width:5px}.a{font-size:15px;font-style:italic;fill:#d7dcdd;stroke-width:4px}</style>']
    i = 0
    for name, slug, p in f["rooms"]:
        if slug:
            o.append(f'<polygon points="{pts(p)}" fill="{PALETTE[i % len(PALETTE)]}" fill-opacity=".5"/>')
            i += 1
        else:
            o.append(f'<polygon points="{pts(p)}" fill="#8a959a" fill-opacity=".14"/>')
            if name in ("", "Closet", "Stairs", "Pantry"):
                o.append(f'<polygon points="{pts(p)}" fill="url(#h)"/>')
    for _, _, p in f["rooms"]:
        o.append(f'<polygon points="{pts(p)}" fill="none" stroke="#9aa5a9" stroke-width="5"/>')
    for name, slug, p in f["rooms"]:
        if not name:
            continue
        cx, cy = centroid(p)
        if slug:
            o.append(f'<text class="n" x="{cx:.0f}" y="{cy - 6:.0f}">{name}</text>')
        elif area(p) > 6000:
            o.append(f'<text class="a" x="{cx:.0f}" y="{cy + 5:.0f}">{name}</text>')
    o.append("</svg>")
    return "\n".join(o)


def highlight(floor, slug):
    f = FLOORS[floor]
    p = next(p for _, s, p in f["rooms"] if s == slug)
    return (svg_open(f["view"]) +
            f'<polygon points="{pts(p)}" fill="{HIGHLIGHT}" fill-opacity=".45" stroke="{HIGHLIGHT}" stroke-width="7"/></svg>')


def blank(floor):
    return svg_open(FLOORS[floor]["view"]) + "</svg>"


def card(floor):
    """picture-elements card: background, selection highlights (no pointer
    events), one tap target per room sized to its bounding box (smaller
    rooms on top), and the room's last-cleaned age under its name."""
    f = FLOORS[floor]
    vx, vy, vw, vh = f["view"]
    url = lambda n: f"/local/floorplans/{n}.svg?v={VERSION}"
    pct = lambda v, o, s: f"{(v - o) / s * 100:.2f}%"
    robots = [(n, s, p) for n, s, p in f["rooms"] if s]
    L = ["type: picture-elements",
         f"image: {url(floor)}",
         "grid_options:",
         "  columns: full",
         "elements:"]
    for name, slug, p in robots:
        L += [f"  # {name}: selected highlight",
              "  - type: image",
              f"    entity: input_boolean.clean_room_{slug}",
              f"    image: {url(floor + '-blank')}",
              "    state_image:",
              f'      "on": {url(floor + "-" + slug)}',
              f'      "off": {url(floor + "-blank")}',
              "    tap_action:",
              "      action: none",
              "    hold_action:",
              "      action: none",
              "    style:",
              "      left: 50%",
              "      top: 50%",
              "      width: 100%",
              "      pointer-events: none"]
    for name, slug, p in sorted(robots, key=lambda r: -area(r[2])):
        xs = [x for x, _ in p]
        ys = [y for _, y in p]
        L += [f"  # {name}: tap to select, hold to clean now",
              "  - type: image",
              f"    entity: input_boolean.clean_room_{slug}",
              f"    image: {url(floor + '-blank')}",
              "    tap_action:",
              "      action: toggle",
              "    hold_action:",
              "      action: perform-action",
              "      perform_action: button.press",
              "      target:",
              f"        entity_id: button.{f['robot']}_clean_{slug}",
              "      confirmation:",
              f"        text: Clean the {name} now?",
              "    style:",
              f"      left: {pct((min(xs) + max(xs)) / 2, vx, vw)}",
              f"      top: {pct((min(ys) + max(ys)) / 2, vy, vh)}",
              f"      width: {(max(xs) - min(xs)) / vw * 100:.2f}%",
              f"      height: {(max(ys) - min(ys)) / vh * 100:.2f}%",
              "      opacity: 0"]
    for name, slug, p in robots:
        cx, cy = centroid(p)
        L += [f"  # {name}: last cleaned",
              "  - type: state-label",
              "    entity: sensor.room_cleaning_ages",
              f"    attribute: {slug}",
              "    tap_action:",
              "      action: none",
              "    hold_action:",
              "      action: none",
              "    style:",
              f"      left: {pct(cx, vx, vw)}",
              f"      top: {pct(cy + 18, vy, vh)}",
              "      pointer-events: none",
              "      color: '#ffffff'",
              "      font-size: 11px",
              "      white-space: nowrap",
              "      text-shadow: 0 0 3px #000, 0 0 2px #000"]
    return "\n".join(L)


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--card":
        print(card(sys.argv[2]))
        return
    os.makedirs(OUT, exist_ok=True)
    files = {}
    for floor, f in FLOORS.items():
        files[f"{floor}.svg"] = background(floor)
        files[f"{floor}-blank.svg"] = blank(floor)
        for _, slug, _ in f["rooms"]:
            if slug:
                files[f"{floor}-{slug}.svg"] = highlight(floor, slug)
    for name, body in files.items():
        with open(os.path.join(OUT, name), "w") as fh:
            fh.write(body + "\n")
    print("\n".join(sorted(files)))


if __name__ == "__main__":
    main()
