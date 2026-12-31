"""OrcaSlicer 2.6's own MCP server behind the Remote API's routes.

BuiltinClient is an OrcaClient whose requests go to the built-in server's tools (builtin.py) in place of HTTP
routes, so a tool written for the OrcaSlicer MCP build runs on stock OrcaSlicer 2.6 unchanged, with the same range
checks and the same lock on script, G-code and connection settings. It answers the routes the judgement tools
need: status, settings, slicing, slice results, objects and G-code. Any other route is "not available here":
OrcaSlicer's own server already has tools for those (objects, plates, presets, projects).
"""
from __future__ import annotations

import math

from .builtin import Blocked, Builtin, BuiltinError, TYPES
from .client import OrcaClient
from .config import Config
from .guard import BlockedKey
from .errors import ApiError, Conflict, NotFound, Validation, error_from_status

# The Remote API calls the process preset "print".
_API_TYPE = {"printer": "printer", "process": "print", "filament": "filament"}
# Per address: a slice that failed, until the next one. OrcaSlicer keeps a finished slice's numbers itself.
_FAILED: dict[str, str] = {}


class BuiltinClient(OrcaClient):
    def __init__(self):
        self._b = Builtin()
        self._cfg = Config(base_url=self._b._url, token="", timeout=30, source="builtin")
        self._http = self._b._http
        self._types: dict[str, str] | None = None

    async def _request(self, method: str, path: str, *, json=None, params=None, timeout=None,
                       _count: bool = True, headers=None) -> dict:
        handler = _ROUTES.get((method, path.removeprefix("/api/v1")))
        if handler is None or params:
            raise NotFound("not available on OrcaSlicer's built-in MCP server through this connector; OrcaSlicer's "
                           "own MCP tools cover it", route_missing=True)
        try:
            return await handler(self, json)
        except BuiltinError as e:
            raise _api_error(e) from e

    async def get_gcode(self) -> bytes:
        try:
            return await self._b.gcode()
        except BuiltinError as e:
            raise _api_error(e) from e

    # --- routes -------------------------------------------------------------------------

    async def _status(self, _body) -> dict:
        app = await self._b.call("app_state")
        presets = app.get("presets") or {}
        return {"backend": "builtin", "version": app.get("version"),
                "project": app.get("project"), "object_count": app.get("objects"),
                "slicing": bool(app.get("slicing")), "slice_result_valid": (await self._plate()).get("sliced") is True,
                "presets": {"printer": presets.get("printer"), "print": presets.get("process"),
                            "filament": presets.get("filaments") or []},
                "modified": {_API_TYPE[t]: sorted(await self._b.edits(t)) for t in TYPES},
                "capabilities": []}

    async def _plate(self) -> dict:
        return next((p for p in (await self._b.call("plate_list")).get("items") or [] if p.get("current")), {})

    async def _all(self) -> dict[str, dict[str, str]]:
        """Every setting of each preset type, {type: {key: value}}."""
        out = {}
        for t in TYPES:
            values, offset = {}, 0
            while True:
                page = await self._b.call("settings_list", {"type": t, "limit": 500, "offset": offset})
                values.update({i["key"]: i["value"] for i in page.get("items") or []})
                offset = page.get("next_offset")
                if not offset:
                    break
            out[t] = values
        self._types = {k: t for t in TYPES for k in out[t]}
        return out

    async def _get_config(self, _body) -> dict:
        cfg = {k: v for values in (await self._all()).values() for k, v in values.items()}
        plate = await self._plate()
        if plate.get("curr_bed_type") is not None:
            cfg["curr_bed_type"] = plate["curr_bed_type"]  # a project setting; the plate knows what it prints with
        return {"config": cfg}

    async def _put_config(self, changes) -> dict:
        if self._types is None:
            await self._all()
        unknown = {k: "unknown_key" for k in changes or {} if k not in self._types}
        if unknown:
            raise Validation("invalid_keys: " + ", ".join(sorted(unknown)) + ". Nothing was changed.", unknown)
        for t in TYPES:
            values = {k: v for k, v in changes.items() if self._types[k] == t}
            if not values:
                continue
            before = await self._b.edits(t)
            try:
                await self._b.call("settings_set", {"type": t, "values": values})
            except Blocked as e:
                # The setting asks a question before it applies (spiral vase, layer height past the printer's
                # limits). End the dialog unanswered, since only a person should pick, and undo what it applied.
                await self._b.call("dialog_answer", {"button": "cancel"})
                if e.job:
                    await self._b.call("app_wait", {"for": "job", "job": e.job})
                await self._b.put_back(t, before)
                raise Validation(f"needs_an_answer: OrcaSlicer asks before it applies this: {e} Ask the user to make "
                                 "this change in the OrcaSlicer window. Nothing was changed.", {k: "needs_an_answer" for k in values})
        return {"applied": sorted(changes or {}), "errors": {}}

    async def _preset_config(self, body) -> dict:
        kind = {v: k for k, v in _API_TYPE.items()}.get((body or {}).get("type"))
        if kind is None:
            raise Validation("unknown_preset_type")
        values, offset = {}, 0
        while True:
            page = await self._b.call("settings_list", {"type": kind, "preset": body.get("name"), "limit": 500,
                                                        "offset": offset})
            values.update({i["key"]: i["value"] for i in page.get("items") or []})
            offset = page.get("next_offset")
            if not offset:
                return {"config": values}

    async def _judge_keys(self, keys: list[str]) -> None:
        """OrcaSlicer's own server has no lock on these settings, so this connector always refuses them."""
        e = BlockedKey(keys)
        e.args = ("blocked_by_local_policy: " + ", ".join(sorted(keys)) + " can't be changed through this "
                  "connector. Scripts, custom G-code, slicing plugins, printer connection settings and the "
                  "printer model can run code or drive the printer. Ask the user to make this change in the "
                  "OrcaSlicer window.",)
        raise e

    async def _slice(self, _body) -> dict:
        """The Remote API starts a slice and returns; plate_slice waits for it, so this does too."""
        url = self._cfg.base_url
        _FAILED.pop(url, None)
        if (await self._plate()).get("sliced") is True:
            return {"already_valid": True}
        plate = ((await self._b.slice(1800)).get("plates") or [{}])[0]
        outcome = plate.get("outcome")
        if outcome == "empty":
            raise error_from_status(422, {"error": "nothing_to_slice"})
        if outcome != "ok":
            _FAILED[url] = str(plate.get("error") or outcome or "slice_failed")
        return {"already_valid": False, "started": True}

    async def _slice_status(self, _body) -> dict:
        app = await self._b.call("app_state")
        if app.get("slicing"):
            return {"state": "slicing", "percent": -1, "message": "", "stats": None, "warnings": []}
        warnings = [{"message": " ".join(str(n.get("text", "")).split()), "level": 1}
                    for n in app.get("notifications") or [] if n.get("level") == "warning"]
        try:
            stats = await self._b.call("plate_slice_stats", {"include": ["features"]})
        except BuiltinError:
            failed = _FAILED.get(self._cfg.base_url)
            return {"state": "error" if failed else "idle", "percent": -1, "message": failed or "",
                    "stats": None, "warnings": warnings, "valid": False}
        s = stats.get("summary") or {}
        roles = [{"role": name, "time_s": f.get("time_s"), "percent": f.get("percent"), "filament_g": f.get("g")}
                 for name, f in (stats.get("features") or {}).items()]
        return {"state": "done", "percent": 100, "message": "", "valid": True, "warnings": warnings,
                "stats": {"estimated_time_seconds": s.get("time_s"), "filament_used_g": s.get("filament_g"),
                          "filament_used_m": s.get("filament_m"), "filament_cost": s.get("filament_cost"),
                          "layer_count": s.get("layers")},
                "breakdown": {"mode": "normal", "total_time_s": s.get("time_s"), "roles": roles}}

    async def _cancel(self, _body) -> dict:
        return {"cancelled": bool((await self._b.call("job_cancel")).get("was_running"))}

    async def _objects(self, _body) -> dict:
        listed = await self._b.call("object_list", {"detail": True, "limit": 500})
        objects = []
        for plate in [*(listed.get("plates") or []), {"objects": listed.get("outside") or []}]:
            for o in plate.get("objects") or []:
                first = (o.get("instances") or [{}])[0]
                objects.append({
                    "id": o.get("id"), "index": o.get("index"), "name": o.get("name"),
                    "instances": len(o.get("instances") or [1]), "plate": plate.get("index"),
                    "size_mm": (o.get("bbox") or {}).get("size") or o.get("size"),
                    # Radians, as the Remote API reports them; OrcaClient.get_objects turns them into degrees.
                    "transform": {"offset": first.get("offset"), "scale": first.get("scale"),
                                  "rotation": [math.radians(d) for d in first.get("rotation_deg") or []]}})
        return {"objects": objects}


_ROUTES = {
    ("GET", "/status"): BuiltinClient._status,
    ("GET", "/config"): BuiltinClient._get_config,
    ("PUT", "/config"): BuiltinClient._put_config,
    ("POST", "/preset/config"): BuiltinClient._preset_config,
    ("POST", "/slice"): BuiltinClient._slice,
    ("GET", "/slice/status"): BuiltinClient._slice_status,
    ("POST", "/slice/cancel"): BuiltinClient._cancel,
    ("GET", "/objects"): BuiltinClient._objects,
}


def _api_error(e: BuiltinError) -> ApiError:
    if e.code in ("plate_not_sliced", "slicing_in_progress"):
        return Conflict(str(e))
    return Validation(str(e)) if e.code == "invalid_argument" else ApiError(str(e))
