"""OrcaSlicer 2.6's own MCP server behind the Remote API's routes.

BuiltinClient is an OrcaClient whose requests go to the built-in server's tools (builtin.py) in place of HTTP
routes, so a tool written for the OrcaSlicer MCP build runs on stock OrcaSlicer 2.6 unchanged, with the same range
checks and the same lock on script, G-code and connection settings. It answers the routes the judgement tools
need: status, settings, slicing, slice results and G-code, plus loading, placing and deleting models, plates,
presets, filament slots, per-object settings and saving or starting a project. Opening a project is left out: the
Remote API refuses one that brings its own scripts or G-code, and nothing here can check that first. Any other route is "not available here": OrcaSlicer's own server already has tools for those.
"""
from __future__ import annotations

import math
import re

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
        path = path.removeprefix("/api/v1")
        for (verb, pattern), handler in _ROUTES.items():
            if verb == method and (m := re.fullmatch(pattern, path)) and not params:
                break
        else:
            raise NotFound("not available on OrcaSlicer's built-in MCP server through this connector; OrcaSlicer's "
                           "own MCP tools cover it", route_missing=True)
        try:
            return await handler(self, json, *map(int, m.groups()))
        except Blocked as e:
            # OrcaSlicer asks a question before it goes on. End it unanswered, since only a person should pick.
            await self._b.call("dialog_answer", {"button": "cancel"})
            if e.job:
                await self._b.call("app_wait", {"for": "job", "job": e.job})
            raise Validation(f"needs_an_answer: OrcaSlicer asks before it does this: {e} Ask the user to do it in "
                             "the OrcaSlicer window.")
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
                "capabilities": ["preset_slot", "plate_name", "filament_add"]}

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
        kind = self._kind(body)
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
                    "bbox_min": (o.get("bbox") or {}).get("min"), "bbox_max": (o.get("bbox") or {}).get("max"),
                    # Radians, as the Remote API reports them; OrcaClient.get_objects turns them into degrees.
                    "transform": {"offset": first.get("offset"), "scale": first.get("scale"),
                                  "rotation": [math.radians(d) for d in first.get("rotation_deg") or []]}})
        return {"objects": objects}


    # --- models and objects ---------------------------------------------------------------

    async def _model(self, body) -> dict:
        r = await self._b.call("project_import", {"paths": [body["path"]], "silent": True}, wait_s=130)
        return {"loaded": True, "added": r.get("added"), "names": r.get("names"), "object_count": r.get("objects")}

    async def _delete_object(self, _body, obj_id) -> dict:
        r = await self._b.call("object_delete", {"object_ids": [obj_id], "silent": True})
        return {"deleted": True, "id": obj_id, "object_count": r.get("object_count")}

    async def _duplicate(self, _body, obj_id) -> dict:
        r = await self._b.call("object_set_instances", {"object_id": obj_id, "delta": 1, "silent": True})
        return {"duplicated": True, "id": obj_id, "instances": r.get("count") or r.get("instances")}

    async def _transform(self, body, obj_id) -> dict:
        args = {"object_id": obj_id, **{k: body[k] for k in ("translate", "rotate") if k in body}}
        if len(args) > 1:
            r = await self._b.call("object_transform", args)
        if "scale" in body:  # an absolute factor on the Remote API, so it goes on its own
            r = await self._b.call("object_transform", {"object_id": obj_id, "scale": body["scale"], "mode": "absolute"})
        return {"transformed": True, "id": obj_id, "offset": r.get("offset"), "scale": r.get("scale"),
                "plate": r.get("plate")}

    async def _object_plate(self, body, obj_id) -> dict:
        r = await self._b.call("object_transform", {"object_id": obj_id, "instance": body.get("instance", 0),
                                                    "plate": body["plate"]})
        return {"moved": True, "id": obj_id, "plate": r.get("plate"), "offset": r.get("offset")}

    async def _arrange(self, _body) -> dict:
        r = await self._b.call("object_arrange", {})
        return {"started": True, "off_plate": r.get("off_plate"), "plates": r.get("plates")}

    async def _orient(self, _body) -> dict:
        r = await self._b.call("object_auto_orient", {"object_ids": [o["id"] for o in (await self._objects(None))["objects"]]})
        return {"started": True, "rotations": r.get("rotations")}

    async def _jobs(self, _body) -> dict:
        # Arrange and orient wait for their job here, so there is nothing left to poll for.
        return {"idle": not (await self._b.call("app_state")).get("slicing")}

    async def _object_config(self, changes, obj_id) -> dict:
        r = await self._b.call("settings_set", {"target": "object", "object_id": obj_id, "values": changes})
        return {"applied": sorted(r.get("applied") or changes), "errors": {}}

    # --- project and filament slots ---------------------------------------------------------

    async def _project(self, _body) -> dict:
        app = await self._b.call("app_state")
        project = app.get("project") or {}
        return {"name": project.get("name"), "path": project.get("path") or "", "saved": bool(project.get("path")),
                "dirty": bool(project.get("dirty")), "objects": app.get("objects"),
                "plates": len((await self._b.call("plate_list")).get("items") or []),
                "modified": [_API_TYPE[t] for t in TYPES if await self._b.edits(t)]}

    async def _save_project(self, body) -> dict:
        path = (body or {}).get("path")
        if not path and not (await self._project(None))["saved"]:
            raise Validation("path_required: this project has no file yet, so give the path to save it to")
        r = await self._b.call("project_save", {"path": path, "overwrite": bool(body.get("overwrite"))} if path else {},
                               wait_s=130)
        return {"saved": True, "path": r.get("path") or (await self._project(None))["path"], "bytes": r.get("bytes")}

    async def _new_project(self, body) -> dict:
        how = (body or {}).get("if_unsaved", "fail")
        if how == "save":
            await self._save_project({})
        elif how == "fail" and (await self._project(None))["dirty"]:
            raise error_from_status(409, {"error": "unsaved_changes"})
        r = await self._b.call("project_new", {"silent": True, "discard_changes": how == "discard"})
        return {"created": True, "objects": r.get("objects"), "plates": r.get("plates"),
                "kept_changes": r.get("modified") or {}}

    async def _add_filament(self, body) -> dict:
        if set(body or {}) - {"preset", "colour"}:
            raise NotFound("not available on OrcaSlicer's built-in MCP server through this connector",
                           route_missing=True)
        slot = (await self._b.call("filament_add")).get("filament_slot")
        if body.get("preset"):
            await self._b.call("preset_select", {"type": "filament", "name": body["preset"], "filament_slot": slot})
        if body.get("colour"):
            await self._b.call("filament_set_colour", {"filament_slot": slot, "colour": body["colour"]})
        return {"added": True, "filament": slot, **(await self._filaments(None))}

    async def _delete_filament(self, body, slot) -> dict:
        args = {"filament_slot": slot}
        if (body or {}).get("replace_with"):
            args["merge_into"] = body["replace_with"]
        await self._b.call("filament_delete", args)
        return {"removed": True, "filament": slot, **(await self._filaments(None))}

    # --- plates ---------------------------------------------------------------------------

    async def _plates(self, _body) -> dict:
        plates = (await self._b.call("plate_list")).get("items") or []
        held: dict = {}
        for o in (await self._objects(None))["objects"]:
            held.setdefault(o["plate"], []).append({"id": o["id"], "name": o["name"]})
        rows = [{"index": p.get("index"), "name": p.get("name") or "", "current": bool(p.get("current")),
                 "locked": bool(p.get("locked")), "sliced": bool(p.get("sliced")), "size_mm": p.get("size"),
                 "bed_type": p.get("curr_bed_type"), "objects": held.get(p.get("index"), [])} for p in plates]
        return {"count": len(rows), "current": next((r["index"] for r in rows if r["current"]), None),
                "can_delete": len(rows) > 1, "plates": rows, "off_plate": held.get(None, [])}

    async def _add_plate(self, body) -> dict:
        before = (await self._plate()).get("index")
        r = await self._b.call("plate_add")
        if not (body or {}).get("select", True) and before is not None:
            await self._b.call("plate_select", {"plate": before})
            return {"index": r.get("plate"), "count": len(r.get("plates") or []), "current": before}
        return {"index": r.get("plate"), "count": len(r.get("plates") or []), "current": r.get("current")}

    async def _select_plate(self, _body, index) -> dict:
        return {"current": (await self._b.call("plate_select", {"plate": index})).get("plate")}

    async def _delete_plate(self, _body, index) -> dict:
        r = await self._b.call("plate_delete", {"plate": index})
        return {"deleted": True, "index": index, "count": len(r.get("plates") or []), "current": r.get("current")}

    async def _put_plate(self, body, index) -> dict:
        if set(body or {}) != {"name"}:
            raise NotFound("only a plate's name can be set through this connector on OrcaSlicer's built-in MCP "
                           "server", route_missing=True)
        r = await self._b.call("plate_rename", {"plate": index, "name": body["name"], "silent": True})
        return {"index": index, "name": r.get("name")}

    # --- presets --------------------------------------------------------------------------

    async def _presets(self, _body) -> dict:
        app = (await self._b.call("app_state")).get("presets") or {}
        chosen = {"printer": [app.get("printer")], "process": [app.get("process")], "filament": app.get("filaments") or []}
        out = {}
        for t in TYPES:
            rows, offset = [], 0
            while True:
                page = await self._b.call("preset_list", {"type": t, "limit": 500, "offset": offset})
                rows += [{"name": p.get("name"), "system": bool(p.get("system")), "visible": True,
                          "selected": p.get("name") in chosen[t]} for p in page.get("items") or []]
                offset = page.get("next_offset")
                if not offset:
                    break
            out[_API_TYPE[t]] = rows
        return out

    def _kind(self, body) -> str:
        kind = {v: k for k, v in _API_TYPE.items()}.get((body or {}).get("type"))
        if kind is None:
            raise Validation("unknown_preset_type")
        return kind

    async def _select_preset(self, body) -> dict:
        args = {"type": self._kind(body), "name": body["name"]}
        if body.get("slot") is not None:
            args["filament_slot"] = body["slot"] + 1
        else:
            args["preset_changes"] = "discard"  # as the Remote API does: a switch drops the unsaved edits
        await self._b.call("preset_select", args)
        return {"selected": True, "type": body["type"], "name": body["name"]}

    async def _save_preset(self, body) -> dict:
        if body.get("slot") is not None or body.get("allow_temperature_pairs"):
            raise NotFound("not available on OrcaSlicer's built-in MCP server through this connector",
                           route_missing=True)
        r = await self._b.call("preset_save", {"type": self._kind(body), "name": body["name"],
                                               "detach": bool(body.get("detach"))})
        return {"saved": True, "type": body["type"], "name": r.get("name") or body["name"]}

    async def _delete_preset(self, body) -> dict:
        kind = self._kind(body)
        app = (await self._b.call("app_state")).get("presets") or {}
        if body["name"] in [app.get("printer"), app.get("process"), *(app.get("filaments") or [])]:
            raise Conflict("preset_selected: select another preset first")  # as the Remote API refuses
        await self._b.call("preset_delete", {"type": kind, "name": body["name"]})
        return {"deleted": True, "type": body["type"], "name": body["name"]}

    async def _filaments(self, _body) -> dict:
        rows = (await self._b.call("filament_list")).get("filaments") or []
        edits = await self._b.edits("filament")
        return {"count": len(rows), "multi_filament": len(rows) > 1,
                "filaments": [{"index": r.get("filament_slot", 1) - 1, "preset": r.get("preset"),
                               "filament_type": r.get("type"), "colour": r.get("colour"),
                               "open_in_tab": i == 0, "modified": i == 0 and bool(edits),
                               "modified_keys": sorted(edits) if i == 0 else []} for i, r in enumerate(rows)]}


_ROUTES = {
    ("GET", "/status"): BuiltinClient._status,
    ("GET", "/config"): BuiltinClient._get_config,
    ("PUT", "/config"): BuiltinClient._put_config,
    ("POST", "/preset/config"): BuiltinClient._preset_config,
    ("POST", "/slice"): BuiltinClient._slice,
    ("GET", "/slice/status"): BuiltinClient._slice_status,
    ("POST", "/slice/cancel"): BuiltinClient._cancel,
    ("GET", "/objects"): BuiltinClient._objects,
    ("POST", "/model"): BuiltinClient._model,
    ("DELETE", r"/objects/(\d+)"): BuiltinClient._delete_object,
    ("POST", r"/objects/(\d+)/duplicate"): BuiltinClient._duplicate,
    ("POST", r"/objects/(\d+)/transform"): BuiltinClient._transform,
    ("POST", r"/objects/(\d+)/plate"): BuiltinClient._object_plate,
    ("POST", "/arrange"): BuiltinClient._arrange,
    ("POST", "/orient"): BuiltinClient._orient,
    ("GET", "/jobs/status"): BuiltinClient._jobs,
    ("GET", "/plates"): BuiltinClient._plates,
    ("POST", "/plates"): BuiltinClient._add_plate,
    ("POST", r"/plates/(\d+)/select"): BuiltinClient._select_plate,
    ("DELETE", r"/plates/(\d+)"): BuiltinClient._delete_plate,
    ("PUT", r"/plates/(\d+)"): BuiltinClient._put_plate,
    ("GET", "/presets"): BuiltinClient._presets,
    ("PUT", "/preset"): BuiltinClient._select_preset,
    ("POST", "/preset/save"): BuiltinClient._save_preset,
    ("DELETE", "/preset"): BuiltinClient._delete_preset,
    ("GET", "/filaments"): BuiltinClient._filaments,
    ("POST", "/filaments"): BuiltinClient._add_filament,
    ("DELETE", r"/filaments/(\d+)"): BuiltinClient._delete_filament,
    ("PUT", r"/objects/(\d+)/config"): BuiltinClient._object_config,
    ("GET", "/project"): BuiltinClient._project,
    ("POST", "/project/save"): BuiltinClient._save_project,
    ("POST", "/project/new"): BuiltinClient._new_project,
}


def _api_error(e: BuiltinError) -> ApiError:
    if e.code in ("plate_not_sliced", "slicing_in_progress"):
        return Conflict(str(e))
    return Validation(str(e)) if e.code == "invalid_argument" else ApiError(str(e))
