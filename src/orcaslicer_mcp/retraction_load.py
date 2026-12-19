"""How hard the slice works each filament through the extruder gears, read from the G-code.

Many tiny islands of one filament (small text, QR-code modules, studs) each start and end with a retraction,
and between two retractions the printer may push out less filament than it pulled back. The same few
millimetres of filament then pass back and forth through the drive gears many times: they get chewed, the
print strings, and an AMS-style feeder can fail to unload the filament. The slicer shows nothing about it.

Per filament (T0 is filament 1) this counts retractions, the length retracted and the length extruded, and the
share of retractions that came before the previous retraction's filament had been pushed back out ("short").
Firmware retraction (G10/G11) is counted, but its length is the printer's, so it adds no millimetres.
The warning thresholds are judgement, not measurement: a guide for when to look at the plate.
"""
from __future__ import annotations

import re

_WORD = re.compile(r"([A-Z])(-?\d*\.?\d+)")

# Warn when a filament retracts this share of what it extrudes, or when this share of its retractions is short.
RETRACT_SHARE_WARN = 0.5
SHORT_SHARE_WARN = 0.3
MIN_RETRACTIONS = 50  # fewer than this cannot wear a filament through, whatever the shares


class _Tool:
    __slots__ = ("retractions", "retracted", "extruded", "short", "pending", "since", "last_len", "in_retract")

    def __init__(self) -> None:
        self.retractions = 0
        self.retracted = 0.0
        self.extruded = 0.0
        self.short = 0
        self.pending = 0.0    # retracted and not yet pushed back out
        self.since = 0.0      # extruded since the last retraction ended
        self.last_len = 0.0   # length of the last retraction
        self.in_retract = False


def analyse(text: str) -> dict:
    tools: dict[int, _Tool] = {}
    tool = 0
    relative = False
    e_pos = 0.0

    def cur() -> _Tool:
        return tools.setdefault(tool, _Tool())

    def retract(t: _Tool, mm: float) -> None:
        if not t.in_retract:
            t.retractions += 1
            if t.retractions > 1 and t.since < t.last_len:
                t.short += 1
            t.in_retract, t.last_len = True, 0.0
        t.last_len += mm
        t.retracted += mm
        t.pending += mm

    def feed(t: _Tool, mm: float) -> None:
        back = min(mm, t.pending)  # first refill what the last retraction pulled back
        t.pending -= back
        rest = mm - back
        if rest > 0:
            if t.in_retract:
                t.in_retract, t.since = False, 0.0
            t.extruded += rest
            t.since += rest

    for raw in text.splitlines():
        line = raw.split(";", 1)[0].strip().upper()
        if not line:
            continue
        cmd = line.split(None, 1)[0]
        if cmd[0] == "T" and cmd[1:].isdigit():
            tool = int(cmd[1:])
        elif cmd == "M83":
            relative = True
        elif cmd == "M82":
            relative = False
        elif cmd == "G10" and "P" not in line and "L" not in line:  # G10 with P/L sets offsets, not a retraction
            t = cur()
            if not t.in_retract:
                retract(t, 0.0)
        elif cmd == "G11":
            t = cur()
            t.in_retract, t.since = False, 0.0
        elif cmd == "G92":
            words = dict(_WORD.findall(line[3:]))
            if "E" in words:
                e_pos = float(words["E"])
        elif cmd in ("G0", "G1", "G2", "G3"):
            words = dict(_WORD.findall(line[len(cmd):]))
            if "E" not in words:
                continue
            e = float(words["E"])
            delta = e if relative else e - e_pos
            if not relative:
                e_pos = e
            if delta < 0:
                retract(cur(), -delta)
            elif delta > 0:
                feed(cur(), delta)

    rows, warnings = [], []
    for n, t in sorted(tools.items()):
        if not t.retractions and not t.extruded:
            continue
        share = round(t.retracted / t.extruded, 2) if t.extruded else None
        short_share = round(t.short / t.retractions, 2) if t.retractions else 0.0
        rows.append({"filament": n + 1, "retractions": t.retractions, "retracted_mm": round(t.retracted, 1),
                     "extruded_mm": round(t.extruded, 1), "retracted_per_extruded": share,
                     "short_retractions": t.short, "short_share": short_share})
        if t.retractions >= MIN_RETRACTIONS and ((share or 0) >= RETRACT_SHARE_WARN or short_share >= SHORT_SHARE_WARN):
            warnings.append(
                f"Filament {n + 1} retracts {t.retractions} times and pulls back {round(t.retracted)} mm for "
                f"{round(t.extruded)} mm printed; {round(short_share * 100)}% of its retractions come before the last "
                f"one was pushed back out. The same filament passes through the extruder gears again and again, "
                f"which can chew it, string, or make the feeder fail to unload it. Fewer tiny islands of this "
                f"filament, a longer retraction_minimum_travel, or a shorter retraction length helps.")
    return {"filaments": rows, "warnings": warnings}
