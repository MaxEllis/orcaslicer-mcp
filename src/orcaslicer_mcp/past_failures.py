"""Slice-time warning: this plate's geometry was printed before and it went wrong.

A past print went wrong when the user's verdict says so, or, without a verdict, when the job was cancelled or
ended with an error. Each one comes with the settings that differ now, so "same settings as the print that
warped" stands out from "you already changed the fan".

Reads the outcome store only; never writes. Kept out of outcomes.py, which klipper-mcp vendors.
"""
from __future__ import annotations

import datetime
import json
from contextlib import closing

from . import guard, outcomes

# A verdict that starts with one of these is a good print; any other verdict is a problem to relay.
GOOD_VERDICTS = ("clean", "good", "ok", "fine", "great", "perfect", "success")
SHOWN = 3            # past failures listed
MAX_CHANGES = 8      # settings differences listed per failure


def _went_wrong(row) -> bool:
    verdict = (row["human_verdict"] or "").strip().lower()
    if verdict:
        return not verdict.startswith(GOOD_VERDICTS)
    return row["result"] in ("error", "cancelled")


def find(objects: list[dict]) -> tuple[list, int]:
    """(past prints of this geometry that went wrong, newest first; how many prints of it there are)."""
    if not objects or not outcomes.is_available():
        return [], 0
    with closing(outcomes.connect()) as conn:
        rows = conn.execute(
            # a slice the user gave a verdict counts as printed: not every printer reports its jobs
            "SELECT *, COALESCE(printed_at, sliced_at) AS at FROM prints WHERE geometry_hash = ?"
            " AND (printed_at IS NOT NULL OR human_verdict IS NOT NULL) ORDER BY at DESC",
            (outcomes.geometry_hash_for(objects),)).fetchall()
    return [r for r in rows if _went_wrong(r)], len(rows)


def _changes(row, current: dict) -> dict | None:
    """{key: {then, now}} for settings that differ from the failed print's; None when it has no snapshot."""
    try:
        then = json.loads(row["settings_json"] or "null")
    except ValueError:
        then = None
    if not isinstance(then, dict):
        return None
    return {k: {"then": v, "now": current[k]} for k, v in sorted(then.items())
            if k in current and current[k] != v and not guard.is_sensitive(k)}


def _what(row) -> str:
    if row["human_verdict"]:
        return f"you marked it '{row['human_verdict']}'"
    if row["failure_reason"]:
        return f"the printer stopped with '{row['failure_reason']}'"
    return "it was cancelled" if row["result"] == "cancelled" else "it ended with an error"


def describe(failed: list, total: int, current: dict) -> dict:
    """The `past_failures` block of a slice reply. `current` is the full config the plate has now."""
    prints = []
    for r in failed[:SHOWN]:
        day = datetime.datetime.fromtimestamp(r["at"])
        changes = _changes(r, current)
        entry = {"printed": f"{day.day} {day:%b %Y}", "file": r["gcode_filename"], "result": r["result"],
                 "verdict": r["human_verdict"], "failure_reason": r["failure_reason"]}
        if changes is not None:
            entry["settings_changed_since"] = dict(list(changes.items())[:MAX_CHANGES])
            entry["settings_changed_count"] = len(changes)
        prints.append(entry)
    last = prints[0]
    summary = (f"{len(failed)} of {total} past print{'s' if total != 1 else ''} of this plate went wrong. "
               f"The latest was on {last['printed']}: {_what(failed[0])}.")
    n = last.get("settings_changed_count")
    if n == 0:
        summary += " The settings are the same now as they were then."
    elif n:
        keys = ", ".join(last["settings_changed_since"])
        summary += f" {n} setting{'s' if n != 1 else ''} changed since: {keys}{', ...' if n > MAX_CHANGES else ''}."
    return {"count": len(failed), "of": total, "prints": prints, "summary": summary}
