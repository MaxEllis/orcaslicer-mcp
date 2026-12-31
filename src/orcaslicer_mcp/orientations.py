"""Which way up a part prints best: the rotations compare_orientations tries, and the verdict on what each slice
showed. No live API here; the orchestrator in server.py turns the part, slices it and puts it back.

Angles follow OrcaSlicer: an object's rotation is Rz * Ry * Rx, in degrees here, and transform_object adds to the
three numbers, so turning a part that is already rotated needs the difference between two such triplets.
"""
from __future__ import annotations

import math

from .compare import _fmt_time, _grams, _minutes
from .plate_describe import ObjectAcc, contact, islands, support

Matrix = list[list[float]]

AS_IT_STANDS = "as it stands"
AUTO_ORIENT = "auto-orient"
# name -> (turn about the plate's X and Y axes, the part's present axis that ends up vertical)
TURNS: dict[str, tuple[tuple[float, float], str]] = {
    AS_IT_STANDS: ((0, 0), "z"),
    "upside down": ((180, 0), "z"),
    "front side down": ((90, 0), "y"),
    "back side down": ((-90, 0), "y"),
    "left side down": ((0, -90), "x"),
    "right side down": ((0, 90), "x"),
}

# Taller than this many times its narrowest side on the bed, a part is called likely to tip or shake loose.
# A rule of thumb, not a measurement.
NARROW_RATIO = 5.0
# How far below a layer support can end and still hold it (the top gap plus a thick layer), in mm.
SUPPORT_GAP_MM = 0.8


# --- Rotations -----------------------------------------------------------------------------

def matmul(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def transpose(a: Matrix) -> Matrix:
    return [[a[j][i] for j in range(3)] for i in range(3)]


def rotation_matrix(deg: list[float]) -> Matrix:
    (cx, sx), (cy, sy), (cz, sz) = ((math.cos(math.radians(d)), math.sin(math.radians(d))) for d in deg)
    return matmul(matmul([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]], [[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]]),
                  [[1, 0, 0], [0, cx, -sx], [0, sx, cx]])


def euler_deg(m: Matrix) -> list[float]:
    """The triplet rotation_matrix turns back into `m`."""
    sy = max(-1.0, min(1.0, -m[2][0]))
    y = math.asin(sy)
    if abs(sy) > 1 - 1e-9:  # X and Z turn about the same axis: put it all in X
        x, z = math.atan2(sy * m[0][1], m[1][1]), 0.0
    else:
        x, z = math.atan2(m[2][1], m[2][2]), math.atan2(m[1][0], m[0][0])
    return [math.degrees(v) for v in (x, y, z)]


def same_side_down(a: Matrix, b: Matrix) -> bool:
    """Whether two rotations put the same side on the bed, however the part is turned on it."""
    return sum(a[2][i] * b[2][i] for i in range(3)) > math.cos(math.radians(1))


def lift_needed(obj: dict, rotate: list[float] | None, scale: list[float] | None = None) -> float:
    """How far to raise an object so that a turn or a scale leaves none of it under the bed; 0 when it fits as it is.

    OrcaSlicer turns an object about its centre and drops it back onto the bed only when no part of it went below, so
    a flat part stood on its edge otherwise stays half buried and prints cut off. Worked out from the bounding box,
    so it can be too much, never too little, and OrcaSlicer then lowers the object onto the bed. An object the user
    sank into the bed on purpose is left alone.
    """
    lo, hi, t = obj.get("bbox_min"), obj.get("bbox_max"), obj.get("transform") or {}
    offset, rotation, factor = t.get("offset"), t.get("rotation"), t.get("scale") or [1, 1, 1]
    if not (lo and hi and offset and rotation) or lo[2] < -0.01 or not all(factor):
        return 0.0
    before = rotation_matrix(rotation)
    after = rotation_matrix([r + d for r, d in zip(rotation, rotate or [0, 0, 0])])
    grow = [(s / f) for s, f in zip(scale or factor, factor)]
    turn = matmul([[after[i][j] * grow[j] for j in range(3)] for i in range(3)], transpose(before))
    lowest = min(sum(turn[2][a] * ((lo, hi)[corner >> a & 1][a] - offset[a]) for a in range(3))
                 for corner in range(8))
    return max(0.0, -(offset[2] + lowest))


# --- What one slice showed -------------------------------------------------------------------

def mid_air_starts(obj: ObjectAcc, layers: list[tuple[float, float]]) -> list[float]:
    """Heights (mm) where a separate patch of the part begins with neither the part nor support under it."""
    out: list[float] = []
    below: set[tuple[int, int]] = set()
    for idx in sorted(i for i, a in obj.layers.items() if a.cells and i < len(layers)):
        cells, z = obj.layers[idx].cells, layers[idx][0]
        if idx > 0:
            held = set(below)
            j = idx
            while j >= 0 and layers[j][0] >= z - layers[idx][1] - SUPPORT_GAP_MM:
                if j in obj.layers:
                    held |= obj.layers[j].support_cells
                j -= 1
            held = {(x + dx, y + dy) for x, y in held for dx in (-1, 0, 1) for dy in (-1, 0, 1)}
            loose = cells - held
            if loose:
                for patch in islands(cells):
                    x0, y0, x1, y1 = patch["bbox"]
                    inside = [c for c in cells if x0 <= c[0] < x1 and y0 <= c[1] < y1]
                    if all(c in loose for c in inside):
                        out.append(round(z, 2))
        below = cells
    return out


def measure(obj: ObjectAcc, layers: list[tuple[float, float]]) -> dict:
    """The facts a slice's G-code gives about how one part stands."""
    bed = contact(obj)
    first = obj.layers[0].cells | obj.layers[0].support_cells if 0 in obj.layers else set()
    sides = [max(c[a] for c in first) - min(c[a] for c in first) + 1 for a in (0, 1)] if first else [0, 0]
    top = max((layers[i][0] for i, a in obj.layers.items() if a.cells and i < len(layers)), default=0.0)
    sup = support(obj, layers)
    return {
        "height_mm": round(top, 1),
        "bed_contact_mm2": bed["footprint_area_mm2"],
        "stands": bed["class"],
        "narrowest_side_mm": min(sides),
        "needs_support": sup["present"],
        "support_touches_part_mm2": sum(z["area_mm2"] for z in sup["interface_zones"]),
        "mid_air_starts": mid_air_starts(obj, layers),
    }


def problems(row: dict) -> list[str]:
    """Reasons not to print it this way up, in words."""
    out = []
    starts = row.get("mid_air_starts") or []
    if starts:
        out.append(f"{len(starts)} patch{'es' if len(starts) > 1 else ''} would start in mid-air, "
                   f"the first at {starts[0]:g} mm")
    if row.get("stands") == "edge_or_corner":
        out.append("little of it touches the bed")
    side, height = row.get("narrowest_side_mm") or 0, row.get("height_mm") or 0
    if side and height > NARROW_RATIO * side:
        out.append(f"tall and narrow ({height:g} mm on a {side} mm side), so it may tip or shake loose")
    n = len(row.get("warnings") or [])
    if n:
        out.append(f"OrcaSlicer gives {n} warning" + ("s" if n > 1 else ""))
    return out


# --- The verdict -----------------------------------------------------------------------------

def _shown(r: dict) -> tuple:
    """What is compared: the numbers as the table shows them, so the verdict and the table agree."""
    return (_minutes(r["time_s"]), _grams(r["filament_g"]), _grams(r["support_g"]))


def compute(rows: list[dict], goal: str | None) -> dict:
    """Pick an orientation from the rows, the first being the part as it stands."""
    sliced = [r for r in rows if not r.get("error")]
    # A warning every way up gets (a hot bed, say) says nothing about the way up.
    shared = [w for w in (sliced[0]["warnings"] if sliced else []) if all(w in r["warnings"] for r in sliced)]
    for r in rows:
        if not r.get("error"):
            r["warnings"] = [w for w in r["warnings"] if w not in shared]
        r["problems"] = [] if r.get("error") else problems(r)
    sound = [r for r in sliced if not r["problems"]]
    pool = sound or sliced
    best, reason, tradeoff = None, "", None
    if pool:
        easiest = min(pool, key=lambda r: (_shown(r)[2], _shown(r)[0]))
        fastest = min(pool, key=lambda r: (_shown(r)[0], _shown(r)[2]))
        lightest = min(pool, key=lambda r: (_shown(r)[1], _shown(r)[0]))
        winner = next((r for r in pool if all(a <= b for o in pool for a, b in zip(_shown(r), _shown(o)))), None)
        if not sound:
            reason = "every way up has a problem"
        elif goal:
            best = {"least_support": easiest, "fastest": fastest, "least_filament": lightest}[goal]
            reason = {"least_support": "least support", "fastest": "fastest", "least_filament": "least filament"}[goal]
        elif winner is not None:
            best, reason = winner, "no other way up is faster, lighter or needs less support"
        else:
            reason = "no single way up wins on support, time and filament"
        if best is None:
            tradeoff = {"least_support": easiest["name"], "fastest": fastest["name"],
                        "least_filament": lightest["name"]}

    if best is not None:
        headline = (f"Keep it {AS_IT_STANDS}: {reason}." if best["name"] == AS_IT_STANDS
                    else f"Recommended: {best['name']} ({reason}).")
    elif tradeoff is not None:
        headline = (f"No clear winner: {tradeoff['least_support']} needs the least support, "
                    f"{tradeoff['fastest']} is fastest, {tradeoff['least_filament']} uses the least filament.")
        if not sound:
            headline = "Every way up has a problem; see the notes. " + headline
    else:
        headline = "It did not slice any way up."

    lines = ["| Way up | Time | Filament | Support | Height | Notes |", "|---|---|---|---|---|---|"]
    for r in rows:
        name = f"**{r['name']} ★**" if r is best else r["name"]
        if r.get("error"):
            lines.append(f"| {name} | - | - | - | - | {r['error']} |")
        else:
            support_text = f"{_grams(r['support_g']):.1f} g" if _grams(r["support_g"]) else "none"
            lines.append(f"| {name} | {_fmt_time(r['time_s'])} | {_grams(r['filament_g']):.1f} g | {support_text} | "
                         f"{r['height_mm']:g} mm | {'; '.join(r['problems'])} |")
    return {"headline": headline, "recommended": best["name"] if best else None, "tradeoff": tradeoff,
            "warnings_every_way_up": shared, "table_markdown": "\n".join(lines)}
