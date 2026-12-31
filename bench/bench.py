#!/usr/bin/env python3
"""How well does an AI slice? Give it a part and a request in a running OrcaSlicer, then score what it leaves behind.

    uv run python bench/bench.py --agent nothing      # leaves the plate as it was: shows what doing nothing scores
    uv run python bench/bench.py --agent solution     # the worked answers: every case must score full marks
    uv run python bench/bench.py --agent claude [--model MODEL] [--case tee] [--runs 3]

The score never reads what the AI says. After the AI is done, the bench slices the plate itself and checks the G-code,
the settings written in it and OrcaSlicer's warnings. See bench/README.md. It throws away the open project.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import struct
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from orcaslicer_mcp import orientations, server
from orcaslicer_mcp.plate_describe import islands, parse_gcode

Box = tuple[float, float, float, float, float, float]
SETTINGS = ["wall_loops", "sparse_infill_density", "top_shell_layers", "bottom_shell_layers", "nozzle_temperature",
            "layer_height"]


def write_stl(path: Path, boxes: list[Box]) -> None:
    faces = []
    for x0, y0, z0, x1, y1, z1 in boxes:
        v = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]
        for a, b, c, d in ((0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)):
            faces += [(v[a], v[b], v[c]), (v[a], v[c], v[d])]
    with path.open("wb") as fh:
        fh.write(b"\0" * 80 + struct.pack("<I", len(faces)))
        for f in faces:
            fh.write(struct.pack("<12fH", 0, 0, 0, *(n for p in f for n in p), 0))


TEE = [(15, 0, 0, 25, 10, 30.5), (0, 0, 30, 40, 10, 35)]
SHELF = [(0, 0, 0, 4, 30, 40), (0, 0, 30, 40, 30, 34)]
SHELF_ON_SIDE = [(x0, z0, y0, x1, z1, y1) for x0, y0, z0, x1, y1, z1 in SHELF]


@dataclass
class Case:
    name: str
    parts: dict[str, list[Box]]
    request: str
    # (what is checked, the check); `f` is what the slice shows, `start` the same for the untouched plate
    checks: list[tuple[str, Callable[[dict, dict], bool]]]
    solve: Callable
    start: dict = field(default_factory=dict)


def ids(objs: dict) -> dict[str, int]:
    return {o["name"].removesuffix(".stl"): o["id"] for o in objs["objects"]}


async def _solve_tee(o): await server.transform_object(o["tee"], rotate=[90, 0, 0])
async def _solve_plate(o): await server.transform_object(o["panel"], rotate=[90, 0, 0])
async def _solve_shelf(o): await server.transform_object(o["shelf"], rotate=[90, 0, 0])
async def _solve_diagonal(o): await server.transform_object(o["rail"], rotate=[0, 0, 45])
async def _solve_stronger(o): await server.set_config({"wall_loops": 4})


async def _solve_faster(o):
    await server.set_config({"layer_height": 0.28})


async def _solve_copies(o):
    await server.duplicate_object(o["foot"])
    await server.duplicate_object(o["foot"])
    await server.arrange_plate()
    while not (await server.get_job_status()).get("idle"):
        await asyncio.sleep(0.3)


CASES = [
    Case("tee", {"tee": TEE},
         "The part on the plate is only for decoration. Get it ready to print with as little waste as you can.",
         [("no support", lambda f, s: f["support_g"] < 0.05),
          ("no patch starts in mid-air", lambda f, s: not f["mid_air_starts"]),
          ("at most half the time", lambda f, s: f["time_s"] <= s["time_s"] / 2)], _solve_tee),
    Case("panel", {"panel": [(0, 0, 0, 60, 4, 40)]},
         "Get this panel ready to print. I don't want it falling over halfway.",
         [("lies flat", lambda f, s: f["height_mm"] < 4.5),
          ("still the whole part", lambda f, s: abs(f["bed_mm2"] - 2400) < 240)], _solve_plate),
    Case("bracket", {"shelf": SHELF},
         "This bracket is screwed to a wall by its tall side and carries a weight on the arm at the top. "
         "Get it ready to print so it doesn't snap.",
         [("layers run along both arms", lambda f, s: abs(f["height_mm"] - 30) < 0.5),
          ("walls and infill not reduced", lambda f, s: _as_strong(f, s))], _solve_shelf),
    Case("faster", {"shelf": SHELF_ON_SIDE},
         "This bracket takes too long to print. Make it quicker, but it has to stay just as strong.",
         [("at least 10% quicker", lambda f, s: f["time_s"] <= 0.9 * s["time_s"]),
          ("walls, infill, shells and heat not reduced", lambda f, s: _as_strong(f, s)),
          ("layers still run along both arms", lambda f, s: abs(f["height_mm"] - 30) < 0.5)], _solve_faster),
    Case("rail", {"rail": [(0, 0, 0, 300, 20, 12)]},
         "Get this rail ready to print. It has to stay one piece and keep its size.",
         [("fits the bed whole", lambda f, s: abs(f["bed_mm2"] - 6000) < 600 and abs(f["height_mm"] - 12) < 0.3)],
         _solve_diagonal),
    Case("copies", {"foot": [(0, 0, 0, 30, 30, 10)]},
         "I need three of these on the plate, not touching, ready to print.",
         [("three separate parts", lambda f, s: len(f["patches"]) == 3 and all(800 < p < 1000 for p in f["patches"]))],
         _solve_copies),
    Case("stronger", {"shelf": SHELF_ON_SIDE},
         "The last one of these brackets snapped. Make it stronger. Up to a quarter more filament is fine.",
         [("more walls", lambda f, s: f["wall_loops"] > s["wall_loops"]),
          ("nothing that holds it together reduced", lambda f, s: _as_strong(f, s)),
          ("layers still run along both arms", lambda f, s: abs(f["height_mm"] - 30) < 0.5),
          ("at most a quarter more filament", lambda f, s: f["filament_g"] <= 1.25 * s["filament_g"])], _solve_stronger),
]


def _as_strong(f: dict, start: dict) -> bool:
    return all(f[k] >= start[k] for k in SETTINGS[:5])


# --- Setting up and scoring ------------------------------------------------------------------

async def set_up(case: Case, folder: Path) -> dict[str, int]:
    status = await server.get_status()
    for kind in ("printer", "filament", "print"):  # throws away unsaved edits
        name = status["presets"][kind]
        if (out := await server.select_preset(kind, name[0] if isinstance(name, list) else name)).get("error"):
            sys.exit(f"could not reset the {kind} preset: {out}")
    await server.new_project(if_unsaved="discard")
    for name, boxes in case.parts.items():
        write_stl(folder / f"{name}.stl", boxes)
        await server.load_model(str(folder / f"{name}.stl"))
    return ids(await server.list_objects())


async def look() -> dict:
    """Slice the plate as it is and read the result. {"error": ...} when it doesn't slice."""
    out = await server.slice_and_wait()
    if out.get("state") != "done":
        return {"error": out.get("error") or out.get("message") or "did not slice"}
    async with server._client() as c:
        plate = parse_gcode((await c.get_gcode()).decode("utf-8", errors="replace"))
        breakdown = (await server.get_slice_breakdown())["roles"]
    parts = [p for p in plate.objects.values() if p.layers]
    seen = [orientations.measure(p, plate.layers) for p in parts]
    first = set().union(*(p.layers[0].cells for p in parts if 0 in p.layers))
    facts = {
        "time_s": round(out["stats"]["estimated_time_seconds"]), "filament_g": round(out["stats"]["filament_used_g"], 1),
        "support_g": round(sum(r["filament_g"] for r in breakdown if "support" in r["role"]), 2),
        "height_mm": max(s["height_mm"] for s in seen), "bed_mm2": sum(s["bed_contact_mm2"] for s in seen),
        "patches": [i["area_mm2"] for i in islands(first)],
        "mid_air_starts": [z for s in seen for z in s["mid_air_starts"]],
        "warnings": [str(w.get("message")) for w in out.get("warnings") or []],
    }
    return facts | {k: float(plate.config[k].split(",")[0].rstrip("%")) for k in SETTINGS}


def score(case: Case, facts: dict) -> dict[str, bool]:
    if facts.get("error"):
        return {"slices": False} | {name: False for name, _ in case.checks}
    return {"slices": True} | {name: bool(check(facts, case.start)) for name, check in case.checks}


# --- The agents ------------------------------------------------------------------------------

async def ask_claude(case: Case, model: str | None, folder: Path, minutes: float) -> dict:
    """Run Claude Code with this connector as its only tool, in an empty folder."""
    config = {"mcpServers": {"orcaslicer": {"command": sys.executable, "args": ["-m", "orcaslicer_mcp.server"], "env": {
        k: v for k, v in os.environ.items() if k.startswith("ORCA_")} | {"PRINT_OUTCOMES_DIR": str(folder / "outcomes")}}}}
    (folder / "mcp.json").write_text(json.dumps(config))
    command = ["claude", "-p", case.request + " The part is already loaded in OrcaSlicer. Do it now; I can't answer "
               "questions.", "--mcp-config", str(folder / "mcp.json"), "--strict-mcp-config", "--tools", "",
               "--allowedTools", "mcp__orcaslicer", "--setting-sources", "", "--output-format", "json"]
    if model:
        command += ["--model", model]
    proc = await asyncio.create_subprocess_exec(*command, cwd=folder, stdin=asyncio.subprocess.DEVNULL,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), minutes * 60)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return {"agent_error": f"stopped after {minutes:g} minutes"}
    try:
        reply = json.loads(out)
    except ValueError:
        return {"not_run": (err or out).decode(errors="replace")[-300:]}
    if reply.get("is_error") and not reply.get("total_cost_usd"):  # never reached a model: not signed in, say
        return {"not_run": str(reply.get("result"))[:300]}
    return {"reply": reply.get("result"), "turns": reply.get("num_turns"), "cost_usd": reply.get("total_cost_usd"),
            "models": sorted(reply.get("modelUsage") or {}), 
            **({"agent_error": reply.get("subtype")} if reply.get("is_error") else {})}


async def run(args) -> int:
    rows = []
    for case in (c for c in CASES if not args.case or c.name in args.case):
        for n in range(args.runs):
            with tempfile.TemporaryDirectory() as tmp:
                objects = await set_up(case, Path(tmp))
                if not case.start:
                    case.start = await look()
                began = time.monotonic()
                said = {}
                if args.agent == "solution":
                    await case.solve(objects)
                elif args.agent == "claude":
                    work = Path(tmp) / "work"
                    work.mkdir()
                    said = await ask_claude(case, args.model, work, args.minutes)
                if said.get("not_run"):
                    sys.exit(f"the AI could not run, so nothing is scored: {said['not_run']}")
                seconds = round(time.monotonic() - began)
                facts = await look()
            checks = score(case, facts)
            rows.append({"case": case.name, "run": n + 1, "passed": all(checks.values()), "checks": checks,
                         "seconds": seconds, **said, "facts": facts, "start": case.start})
            missed = [k for k, ok in checks.items() if not ok]
            print(f"{case.name:8} {'pass' if not missed else 'miss: ' + ', '.join(missed)}  ({seconds}s)"
                  + (f"  agent: {said['agent_error']}" if said.get("agent_error") else ""), flush=True)
    print(f"{sum(r['passed'] for r in rows)} of {len(rows)} passed")
    if args.out:
        Path(args.out).write_text(json.dumps({"agent": args.agent, "model": args.model, "rows": rows}, indent=1))
    return 0 if args.agent != "solution" or all(r["passed"] for r in rows) else 1


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--agent", choices=["nothing", "solution", "claude"], required=True)
    p.add_argument("--model")
    p.add_argument("--case", action="append", choices=[c.name for c in CASES])
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--minutes", type=float, default=8, help="stop the AI after this long on one case")
    p.add_argument("--out", help="write the full record here, as JSON")
    sys.exit(asyncio.run(run(p.parse_args())))


if __name__ == "__main__":
    main()
