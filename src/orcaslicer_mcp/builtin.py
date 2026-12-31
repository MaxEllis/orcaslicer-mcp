"""Prototype: compare_slices and describe_plate on OrcaSlicer's own MCP server (2.6.0-dev nightly builds).

OrcaSlicer 2.6 serves MCP itself, at http://127.0.0.1:13619/mcp with a token in `<datadir>/mcp/server.json`. This
module calls its tools in place of our Remote API, so the two tools that add judgement run with no fork and no
plugin. ORCA_BACKEND=builtin turns it on; ORCA_MCP_URL and ORCA_MCP_TOKEN name a server by hand.

What each tool is built on:
- compare_slices: settings_get (a key's type, and the unsaved edits to put back), settings_set, plate_slice.
- describe_plate: project_export writes the G-code to a file this process reads (both run on one computer: the
  server binds loopback only), object_list, plate_list and settings_get for the settings check.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import time
from pathlib import Path

import httpx

from .discovery import datadir_candidates, env_value, names_this_computer, pid_alive
from .verify_slice import KEYS as _CHECK_KEYS

TYPES = ("printer", "process", "filament")
NOT_SLICED = {"error": "not_sliced",
              "detail": "There is no finished slice of this plate yet: slice it first (plate_slice)."}


class BuiltinError(Exception):
    """A tool call OrcaSlicer refused. `code` is its error code when the reply carries one."""

    def __init__(self, message: str, code: str | None = None):
        super().__init__(message)
        self.code = code


class Blocked(BuiltinError):
    """The call opened a dialog and waits on it."""

    def __init__(self, reply: dict):
        dialogs = reply.get("dialogs") or [{}]
        super().__init__(" ".join(str(dialogs[0].get("message") or "A dialog opened.").split()), "blocked_by_dialog")
        self.job = reply.get("job")


def enabled() -> bool:
    return env_value("ORCA_BACKEND").lower() == "builtin"


def find() -> tuple[str, str]:
    """(url, token) of the running OrcaSlicer's MCP server."""
    url, token = env_value("ORCA_MCP_URL"), env_value("ORCA_MCP_TOKEN")
    if url and token:
        return url, token
    for d in datadir_candidates():
        try:
            data = json.loads((d / "mcp" / "server.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        url, token = str(data.get("url") or ""), str(data.get("token") or "")
        if url and token and names_this_computer(url) and pid_alive(data.get("pid")) is not False:
            return url, token
    raise BuiltinError("OrcaSlicer's MCP server wasn't found: open OrcaSlicer 2.6 with Preferences > General > "
                       "AI features > MCP server on (set ORCA_DATADIR if it uses its own settings folder).")


class Builtin:
    def __init__(self):
        self._url, self._token = find()
        self._http = httpx.AsyncClient(timeout=70, headers={"Authorization": f"Bearer {self._token}"})
        self._id = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self._http.aclose()

    async def call(self, name: str, args: dict | None = None, wait_s: float = 300) -> dict:
        """One tool call. A call that outlives its reply is waited for; one that opens a dialog raises Blocked."""
        deadline = time.monotonic() + wait_s
        while True:
            try:
                reply = await self._once(name, args or {})
                break
            except BuiltinError as e:  # OrcaSlicer's window was busy (loading a Preview) and says nothing ran
                if time.monotonic() > deadline:
                    raise
                if "modal dialog is open" in str(e) and name != "dialog_answer" and await self._dismiss_notice():
                    continue
                if "safe to retry" not in str(e):
                    raise
                await asyncio.sleep(2)
        while reply.get("status") == "running" and reply.get("job"):
            if time.monotonic() > deadline:
                raise BuiltinError(f"{name} did not finish in {int(wait_s)} s", "timeout")
            reply = await self._once("app_wait", {"for": "job", "job": reply["job"], "timeout_s": 50})
        if reply.get("status") == "blocked_by_dialog":
            raise Blocked(reply)
        return reply

    async def _dismiss_notice(self) -> bool:
        """Close a notice that only has an OK button (slice warnings pop up as one). A question is left alone."""
        dialogs = (await self._once("app_state", {})).get("dialogs") or []
        if not dialogs:
            return False
        if any([b.get("label") for b in d.get("buttons") or []] != ["OK"] for d in dialogs):
            asked = " ".join(str(dialogs[0].get("message") or dialogs[0].get("title") or "").split())
            raise BuiltinError(f"OrcaSlicer is waiting for an answer in its window: {asked} Ask the user to answer "
                               "it there, then try again.", "dialog_open")
        await self._once("dialog_answer", {"button": "OK"})
        return True

    async def _once(self, name: str, args: dict) -> dict:
        self._id += 1
        try:
            resp = await self._http.post(self._url, json={
                "jsonrpc": "2.0", "id": self._id, "method": "tools/call", "params": {"name": name, "arguments": args}})
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise BuiltinError(f"OrcaSlicer's MCP server did not answer {name}: {e}", "unreachable")
        if "error" in body:
            raise BuiltinError(str(body["error"].get("message") or body["error"]), "protocol")
        result = body.get("result") or {}
        text = next((c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"), "")
        if result.get("isError"):
            message, _, tail = text.rpartition("\n")  # "message\n{"code": ...}" when the refusal has a code
            try:
                return _raise(message, json.loads(tail).get("code"))
            except ValueError:
                return _raise(text, None)
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        return parsed if isinstance(parsed, dict) else {"text": text}

    async def slice(self, timeout: int) -> dict:
        """plate_slice's reply. A big plate's Preview can hold OrcaSlicer's window for longer than plate_slice
        waits for it (10 s): the slice is then done but the call fails with no result, so read the result from
        plate_slice_stats, which answers only for an up-to-date slice."""
        try:
            return await self.call("plate_slice", {"timeout_s": max(10, timeout)}, wait_s=timeout)
        except Blocked:
            raise
        except BuiltinError as first:
            if first.code is not None:  # a refusal with a reason, not a lost reply
                raise
            try:
                if await self.idle(timeout):
                    summary = (await self.call("plate_slice_stats", {"include": []}, wait_s=60))["summary"]
                    notes = (await self.call("app_state", wait_s=60)).get("notifications") or []
                    return {"plates": [{**summary, "outcome": "ok"}], "notifications": notes}
            except BuiltinError:
                pass
            raise first

    async def idle(self, seconds: float) -> bool:
        """Wait until OrcaSlicer is doing nothing; False when it still is after `seconds`."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                if (await self._once("app_wait", {"for": "idle", "timeout_s": 50})).get("satisfied"):
                    return True
            except BuiltinError:
                await asyncio.sleep(2)  # the window is too busy to answer
        return False

    async def gcode(self) -> bytes:
        """The current plate's G-code. project_export writes a file and this process reads it: both run on one
        computer, since the server binds loopback only."""
        folder = Path(tempfile.mkdtemp(prefix="orcaslicer-mcp-"))
        try:
            try:
                await self.call("project_export", {"format": "gcode", "path": str(folder / "plate.gcode"),
                                                   "overwrite": True, "silent": True}, wait_s=120)
            except BuiltinError as e:
                # A reply lost to a busy window (see slice): the file is whole once OrcaSlicer is idle.
                if e.code is not None or not await self.idle(120) or not (folder / "plate.gcode").exists():
                    raise
            try:
                return (folder / "plate.gcode").read_bytes()
            except OSError as e:
                raise BuiltinError(f"OrcaSlicer wrote the G-code where this connector can't read it ({e}). Both "
                                   "must run on one computer and see the same temporary folder.",
                                   "gcode_not_readable")
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    async def edits(self, kind: str) -> dict[str, str]:
        """A preset type's unsaved edits, key -> value."""
        out, offset = {}, 0
        while True:
            page = await self.call("settings_get", {"type": kind, "compare": ":saved", "limit": 500, "offset": offset})
            out.update({i["key"]: i["value"] for i in page.get("items") or []})
            offset = page.get("next_offset")
            if not offset:
                return out

    async def put_back(self, kind: str, original: dict[str, str]) -> None:
        """Make a preset type's unsaved edits exactly `original` again. It reads what differs now, so a setting
        OrcaSlicer adjusted by itself after one of ours goes back too."""
        now = await self.edits(kind)
        values = {k: original.get(k) for k in now.keys() | original.keys() if now.get(k) != original.get(k)}
        if values:
            await self.call("settings_set", {"type": kind, "values": values})


def _raise(message: str, code: str | None):
    raise BuiltinError(message, code)


async def compare_results(variants: list[dict], detail: bool, timeout: int) -> tuple[list[dict], str | None]:
    """Slice each variant over the original settings. Returns (one result per variant, restore error or None)."""
    results: list[dict] = []
    restore_error = None
    async with Builtin() as b:
        union = sorted({k for v in variants for k in (v.get("changes") or {})})
        found = await b.call("settings_get", {"keys": union, "include_meta": False, "limit": 500}) if union else {}
        type_of = {i["key"]: i["type"] for i in found.get("items") or []}
        kinds = [t for t in TYPES if t in type_of.values()]
        original = {t: await b.edits(t) for t in kinds}
        tab = (await b.call("app_state")).get("tab")
        try:
            for v in variants:
                changes = v.get("changes") or {}
                r = {"name": v["name"], "changes": changes, "time_s": None, "filament_g": None,
                     "warnings": [], "valid": False, "error": None, "roles": None}
                results.append(r)
                unknown = sorted(k for k in changes if k not in type_of)
                if unknown:
                    r["error"], r["errors"] = "invalid_keys", {k: "unknown setting" for k in unknown}
                    continue
                try:
                    if tab in ("prepare", "preview"):
                        # plate_slice shows the Preview, where the next change would start a slice of its own
                        await b.call("view_set", {"tab": "prepare"})
                    for t in kinds:
                        await b.put_back(t, original[t])  # reset so variants don't stack
                        values = {k: val for k, val in changes.items() if type_of[k] == t}
                        if values:
                            await b.call("settings_set", {"type": t, "values": values})
                    sliced = await b.slice(timeout)
                    plate = (sliced.get("plates") or [{}])[0]
                    notes = sliced.get("notifications") or []
                    r["warnings"] = [" ".join(n["text"].split()) for n in notes if n.get("level") == "warning"]
                    if plate.get("outcome") == "ok":
                        r["time_s"], r["filament_g"], r["valid"] = plate["time_s"], plate["filament_g"], True
                        if detail:
                            r["roles"] = (await b.call("plate_slice_stats", {"include": ["features"]})).get("features")
                    else:
                        r["error"] = plate.get("error") or plate.get("outcome") or sliced.get("status") or "slice_failed"
                except Blocked as e:
                    # A setting that asks before it applies (layer height past the printer's limits, spiral vase).
                    # End the dialog unanswered and report the question; the reset puts the setting back.
                    r["error"] = f"needs_an_answer: {e}"
                    await b.call("dialog_answer", {"button": "cancel"})
                    if e.job:
                        await b.call("app_wait", {"for": "job", "job": e.job})
                except BuiltinError as e:
                    r["error"] = str(e)
        finally:
            try:
                for t in kinds:
                    await b.put_back(t, original[t])
                if tab in ("prepare", "preview"):
                    await b.call("view_set", {"tab": "prepare"})
            except BuiltinError as e:
                restore_error = str(e)
    return results, restore_error


async def plate_inputs() -> dict:
    """What describe_plate reads: {data, objects, live, modified}, or {error, detail}."""
    async with Builtin() as b:
        try:
            data = await b.gcode()
        except BuiltinError as e:
            if e.code in ("plate_not_sliced", "slicing_in_progress"):
                return NOT_SLICED
            return {"error": e.code or "builtin_refused", "detail": str(e)}
        try:
            listed = await b.call("object_list", {"limit": 500})
            objects = [{"name": o["name"], "instances": len(o.get("instances") or [1])}
                       for p in listed.get("plates") or [] for o in p.get("objects") or []]
        except BuiltinError:
            objects = []
        try:  # for the settings check; optional, so a failure only leaves it out
            modified = [k for t in TYPES for k in await b.edits(t)]
            got = await b.call("settings_get", {"keys": list(dict.fromkeys([*_CHECK_KEYS, *modified])),
                                                "include_meta": False, "limit": 500})
            live = {i["key"]: i["value"] for i in got.get("items") or []}
            plate = next((p for p in (await b.call("plate_list")).get("items") or [] if p.get("current")), {})
            for key in ("curr_bed_type", "print_sequence", "spiral_mode"):  # what the plate prints with
                if plate.get(key) is not None:
                    live[key] = plate[key]
        except BuiltinError:
            live, modified = None, None
    return {"data": data, "objects": objects, "live": live, "modified": modified}


def trim_variants(live: dict | None, sliced: dict) -> dict | None:
    """2.6 keeps a filament or printer setting as one value per nozzle variant ("220,220,220,220,220,220"), and
    the G-code holds one per filament. Compare the entries the G-code has."""
    if not live:
        return live
    out = dict(live)
    for key, value in live.items():
        want = len(str(sliced.get(key, "")).split(","))
        parts = str(value).split(",")
        if key in sliced and len(parts) > want:
            out[key] = ",".join(parts[:want])
    return out
