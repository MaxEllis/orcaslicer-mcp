from __future__ import annotations
import asyncio
import contextvars
import json
import math
import time
import httpx
import websockets
from .config import Config
from .errors import (error_from_status, NotReachable, NotFound, ApiError, UiTimeout, OutOfRange,
                     Validation)

POLICY_TOKEN = "blocked_by_remote_api_policy"
from . import settings_schema
from .ranges import out_of_range, not_numbers
from .guard import (BlockedKey, sensitive_keys, changed_keys, check_placeholders,
                    redact_secrets)


# Per tool call: the server sets a one-item list here before a tool runs, and every request
# the call sends to OrcaSlicer flips it, so the server can tell which calls reached it.
REACHED: contextvars.ContextVar = contextvars.ContextVar("orca_reached", default=None)


# Set while compare_slices (or compare_settings) tries variants: every request then carries
# X-Orca-Mcp-Trial: 1, so OrcaSlicer's MCP panel records none of the trial writes and slices.
TRIAL: contextvars.ContextVar = contextvars.ContextVar("orca_trial", default=False)
TRIAL_HEADER = "X-Orca-Mcp-Trial"

# Which OrcaSlicer answered at each address, once /status has been read: "build" (the
# OrcaSlicer MCP build) or "plugin" (the OrcaSlicer MCP plugin on stock OrcaSlicer).
_BACKENDS: dict[str, str] = {}


def known_backend(base_url: str) -> str | None:
    return _BACKENDS.get(base_url)


def _is_local(base_url: str) -> bool:
    host = (httpx.URL(base_url).host or "").lower()
    return host in ("127.0.0.1", "localhost", "::1", "[::1]")


def unreachable_message(base_url: str, e: Exception | None = None) -> str:
    why = (str(e) if e is not None else "") or (type(e).__name__ if e is not None else "")
    backend = _BACKENDS.get(base_url)
    if backend == "build":
        ask = "Is OrcaSlicer open, with Preferences > Remote API turned on?"
    elif backend == "plugin":
        ask = ("Is OrcaSlicer open, with the OrcaSlicer MCP plugin turned on and its permissions "
               "allowed (Plugins dialog > OrcaSlicer MCP)? If it hasn't started, its Config tab there says why.")
    else:
        ask = ("Is OrcaSlicer open, with Preferences > Remote API turned on? With the OrcaSlicer "
               "MCP plugin on stock OrcaSlicer instead: is the plugin turned on, with its permissions "
               "allowed (Plugins dialog > OrcaSlicer MCP)? If it hasn't started, its Config tab there says why.")
    if not _is_local(base_url):
        ask += " OrcaSlicer runs on another computer here: is that computer on and awake, and on the network?"
    return (f"not_reachable: OrcaSlicer isn't answering at {base_url}"
            + (f" ({why})" if why else "") + f". {ask} Ask the user to check.")


def timeout_message(seconds: float | None = None) -> str:
    within = f" within {seconds:g} s" if seconds else " in time"
    return (f"ui_timeout: OrcaSlicer didn't answer{within}; a dialog may be open in its window, "
            "ask the user to look.")


def mark_reached() -> None:
    flag = REACHED.get()
    if flag is not None:
        flag[0] = True


NOTE_PATH = "/api/v1/activity/note"
# A note is never worth a wait: a stuck OrcaSlicer (a dialog open) costs at most this per call.
_NOTE_TIMEOUT_S = 1.5
_NOTE_RETRY_S = 300.0  # an address that had no note route is asked again after this
_NOTE_STUCK_S = 60.0  # an address that timed out on a note is skipped for this long
_NOTE_UNSUPPORTED: dict[str, float] = {}
_NOTE_STUCK: dict[str, float] = {}


def _label(key: str) -> str:
    rec = settings_schema.describe(key) or {}
    return rec.get("full_label") or rec.get("label") or key


# Where the panel's refused row says why (the fork names the Preferences box the same way).
REFUSED_KEYS_DETAIL = ("Scripts, custom G-code and printer connection settings are locked. Tick 'Allow "
                       "script, G-code and connection edits' in Preferences > Remote API to let the "
                       "assistant change them, or change it yourself here.")

# The last /status each address answered, for the sensitive-key decision. Kept briefly, so
# unticking the Preferences box takes effect within seconds.
_STATUS_TTL_S = 5.0
_STATUS_READ_TIMEOUT_S = 5.0
_STATUS_SEEN: dict[str, tuple[float, dict]] = {}
REFUSED_KEYS_DETAIL_PLUGIN = ("The OrcaSlicer MCP plugin never lets the assistant change scripts, custom "
                              "G-code or printer connection settings. Change it yourself here.")


# The AI app this connector serves, from the MCP handshake (server.py sets it): OrcaSlicer's Config tab shows
# "Connected to <app>". A one-item list so the server can set it after import.
CLIENT_HEADER = "X-OrcaSlicer-MCP-Client"
CLIENT_NAME: list = [None]


class OrcaClient:
    def __init__(self, cfg: Config):
        self._cfg = cfg
        self._http = httpx.AsyncClient(
            base_url=cfg.base_url,
            headers={"X-Api-Token": cfg.token, **({CLIENT_HEADER: CLIENT_NAME[0]} if CLIENT_NAME[0] else {})},
            timeout=cfg.timeout,
        )

    async def __aenter__(self) -> "OrcaClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self._http.aclose()

    def _effective_timeout(self, timeout: float | None) -> float:
        return float(timeout) if timeout is not None else float(self._cfg.timeout)

    async def _send(self, method: str, path: str, *, json=None, params=None,
                    timeout: float | None = None, headers: dict | None = None) -> httpx.Response:
        """One request with the transport failures turned into errors an assistant can act on.
        A trial in progress (TRIAL, compare_slices) marks every request it sends."""
        hdrs = dict(headers or {})
        if TRIAL.get():
            hdrs[TRIAL_HEADER] = "1"
        try:
            resp = await self._http.request(
                method, path, json=json, params=params, headers=hdrs or None,
                timeout=timeout if timeout is not None else httpx.USE_CLIENT_DEFAULT)
        except (httpx.ConnectTimeout, httpx.PoolTimeout) as e:
            # No connection at all: OrcaSlicer is closed, or its computer is off or asleep. Only a
            # read or write timeout means OrcaSlicer took the request and then didn't answer.
            raise NotReachable(unreachable_message(self._cfg.base_url, e)) from e
        except httpx.TimeoutException as e:
            raise UiTimeout(timeout_message(self._effective_timeout(timeout))) from e
        except httpx.TransportError as e:
            raise NotReachable(unreachable_message(self._cfg.base_url, e)) from e
        # Any answer from this address ends a skip of panel notes begun when one timed out.
        _NOTE_STUCK.pop(self._cfg.base_url, None)
        if resp.status_code >= 400:
            try:
                body = resp.json()
            except Exception:
                body = {}
            raise error_from_status(resp.status_code, body)
        return resp

    async def _request(self, method: str, path: str, *, json=None, params=None,
                       timeout: float | None = None, _count: bool = True,
                       headers: dict | None = None) -> dict:
        if _count:
            mark_reached()
        resp = await self._send(method, path, json=json, params=params, timeout=timeout,
                                headers=headers)
        data = resp.json()
        if path == "/api/v1/status" and isinstance(data, dict):
            _BACKENDS[self._cfg.base_url] = "plugin" if data.get("backend") == "plugin" else "build"
            _STATUS_SEEN[self._cfg.base_url] = (time.monotonic(), data)
        return data

    async def get_status(self) -> dict:
        data = await self._request("GET", "/api/v1/status")
        # F4: the fork emits presets.filaments (plural), but the rest of the API
        # surface is singular (type=filament, /presets keys, modified.filament).
        # Normalize here so callers see one convention (it holds a list either way).
        presets = data.get("presets")
        if isinstance(presets, dict) and "filaments" in presets:
            presets["filament"] = presets.pop("filaments")
        # Fork v2.4.2-mcp.15 adds project_name and project_dirty beside the path in
        # `project`. Fold the three into one object so a caller sees name, path and
        # dirty together; an older build keeps `project` as the bare path string.
        if "project_dirty" in data:
            data["project"] = {"name": data.pop("project_name", ""),
                               "path": data.get("project") or "",
                               "dirty": bool(data.pop("project_dirty"))}
        return data

    async def get_objects(self) -> dict:
        data = await self._request("GET", "/api/v1/objects")
        # F5: transform_object takes rotate in DEGREES, but the fork reports
        # transform.rotation in RADIANS. Convert the readback to degrees so a
        # set-then-read round-trip is consistent. (placement uses size_mm, not
        # rotation, so this is safe for internal consumers.)
        for obj in data.get("objects") or []:
            rot = obj.get("transform", {}).get("rotation")
            if isinstance(rot, list):
                obj["transform"]["rotation"] = [math.degrees(v) for v in rot]
        return data

    async def delete_object(self, obj_id: int) -> dict:
        return await self._request("DELETE", f"/api/v1/objects/{obj_id}")

    async def duplicate_object(self, obj_id: int) -> dict:
        return await self._request("POST", f"/api/v1/objects/{obj_id}/duplicate")

    # --- Panel notes and connector-side refusals ---------------------------------------

    async def post_note(self, kind: str, text: str, value: str | None = None,
                        detail: str | None = None) -> bool:
        """Add one row to OrcaSlicer's MCP panel (POST /api/v1/activity/note). Builds without
        the route answer 404; that, and any other failure, is silent: a note never decides
        what a tool reports. A trial's header is never sent with it."""
        url = self._cfg.base_url
        now = time.monotonic()
        at = _NOTE_UNSUPPORTED.get(url)
        if at is not None and now - at < _NOTE_RETRY_S:
            return False
        at = _NOTE_STUCK.get(url)
        if at is not None and now - at < _NOTE_STUCK_S:
            return False
        token = TRIAL.set(False)
        try:
            body = {"kind": kind, "text": text}
            if value:
                body["value"] = value
            if detail:
                body["detail"] = detail[:400]
            await self._request("POST", NOTE_PATH, json=body, _count=False, timeout=_NOTE_TIMEOUT_S)
            _NOTE_UNSUPPORTED.pop(url, None)
            _NOTE_STUCK.pop(url, None)
            return True
        except NotFound:
            _NOTE_UNSUPPORTED[url] = time.monotonic()
            return False
        except (UiTimeout, NotReachable):
            _NOTE_STUCK[url] = time.monotonic()
            return False
        except Exception:  # noqa: BLE001 - a note is never worth failing a tool over
            return False
        finally:
            TRIAL.reset(token)

    async def _refused_note(self, text: str, value: str, detail: str) -> None:
        """A connector-side refusal in the MCP panel, except during a comparison: OrcaSlicer
        records nothing for trial requests, and the variant's error reaches the assistant."""
        if TRIAL.get():
            return
        await self.post_note("refused", text, value, detail)

    async def _check_ranges(self, changes: dict, current_reader) -> None:
        """Refuse values outside their setting's range. Only when something fails are the present
        values read (current_reader(keys)), so a value written back unchanged is never refused."""
        bad = not_numbers(changes or {})
        if bad:
            # OrcaSlicer stores text in a number list as 0 without a word, the build and the plugin alike (parity
            # audit 2026-11-24, row 4, checked on both): refuse it here for both.
            details = list(bad.values())
            await self._refused_note(", ".join(_label(k) for k in bad), "Not a number", "; ".join(details))
            raise Validation(f"invalid_values: {'; '.join(details)}. Nothing was changed.",
                             {k: "not_a_number" for k in bad})
        found = out_of_range(changes or {})
        if not found:
            return
        try:
            current = await current_reader(list(found))
        except Exception:  # noqa: BLE001 - without them, judge every value
            current = {}
        found = out_of_range({k: changes[k] for k in found}, current)
        if found:
            await self._refused_note(", ".join(_label(k) for k in found), "Out of range",
                                     "; ".join(r["detail"] for r in found.values()))
            raise OutOfRange(found)

    async def _recent_status(self) -> dict | None:
        """/status as OrcaSlicer reported it within the last few seconds, or None when it can't be
        read now."""
        url = self._cfg.base_url
        seen = _STATUS_SEEN.get(url)
        if seen is not None and time.monotonic() - seen[0] < _STATUS_TTL_S:
            return seen[1]
        try:
            st = await self._request("GET", "/api/v1/status", _count=False,
                                     timeout=_STATUS_READ_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - unreadable: the caller refuses
            return None
        return st if isinstance(st, dict) else None

    async def _judge_keys(self, keys: list[str]) -> None:
        """Protected keys pass when the OrcaSlicer MCP build says its Preferences box 'Allow
        script, G-code and connection edits' is ticked (sensitive_keys_allowed); OrcaSlicer
        checks that box again itself. Otherwise, the plugin, or a /status that can't be read:
        refuse (fail closed)."""
        st = await self._recent_status()
        plugin = (st or {}).get("backend") == "plugin" or (
            st is None and _BACKENDS.get(self._cfg.base_url) == "plugin")
        if st is not None and not plugin and st.get("sensitive_keys_allowed") is True:
            return
        await self._refused_note(", ".join(_label(k) for k in sorted(keys)), "Not allowed",
                                 REFUSED_KEYS_DETAIL_PLUGIN if plugin else REFUSED_KEYS_DETAIL)
        raise BlockedKey(keys, plugin=plugin, status_unknown=st is None and not plugin)

    async def _live_values(self, keys: list[str]) -> dict:
        return await self.get_config(keys, timeout=_NOTE_TIMEOUT_S)

    async def _guard_config(self, changes: dict) -> None:
        """Refuse writes that would change a sensitive key (see guard.py). Writing a key
        back to its current value is allowed."""
        check_placeholders(changes)
        await self._check_ranges(changes, self._live_values)
        hits = sensitive_keys(changes or {})
        if not hits:
            return
        current = await self.get_config(hits)
        changed = changed_keys(changes, hits, current)
        if changed:
            await self._judge_keys(changed)

    async def guard_preset_edit(self, ptype: str, name: str, changes: dict) -> None:
        """The same refusal for edit_preset, judged against the named preset's stored values
        and BEFORE anything is selected: selecting a preset discards the user's unsaved
        overrides, so a refusal must not come after it."""
        check_placeholders(changes)

        async def stored_values(keys):
            cfg = (await self._request("POST", "/api/v1/preset/config", timeout=_NOTE_TIMEOUT_S,
                                       json={"type": ptype, "name": name})).get("config", {})
            return {k: cfg[k] for k in keys if k in cfg}
        await self._check_ranges(changes, stored_values)
        hits = sensitive_keys(changes or {})
        if not hits:
            return
        stored = (await self._request("POST", "/api/v1/preset/config",
                                      json={"type": ptype, "name": name})).get("config", {})
        changed = changed_keys(changes, hits, stored)
        if changed:
            await self._judge_keys(changed)

    async def _check_object_changes(self, changes: dict) -> None:
        """The checks every per-object or per-part setting write goes through."""
        check_placeholders(changes)
        await self._check_ranges(changes, self._live_values)
        hits = sensitive_keys(changes or {})
        if hits:
            await self._judge_keys(hits)

    async def set_object_config(self, obj_id: int, changes: dict) -> dict:
        await self._check_object_changes(changes)
        return await self._request("PUT", f"/api/v1/objects/{obj_id}/config", json=changes)

    async def transform_object(self, obj_id: int, translate=None, rotate=None, scale=None) -> dict:
        body = {}
        if translate is not None:
            body["translate"] = translate
        if rotate is not None:
            body["rotate"] = rotate
        if scale is not None:
            body["scale"] = scale
        return await self._request("POST", f"/api/v1/objects/{obj_id}/transform", json=body)

    async def arrange(self) -> dict:
        return await self._request("POST", "/api/v1/arrange")

    async def orient(self) -> dict:
        return await self._request("POST", "/api/v1/orient")

    async def job_status(self) -> dict:
        return await self._request("GET", "/api/v1/jobs/status")

    # Installed OrcaSlicer plugins (capability "plugins").
    async def get_plugins(self) -> dict:
        return await self._request("GET", "/api/v1/plugins")

    async def set_plugin_config(self, body: dict) -> dict:
        return await self._request("PUT", "/api/v1/plugins/config", json=body)

    async def run_plugin(self, plugin: str, capability: str) -> dict:
        return await self._request("POST", "/api/v1/plugins/run", json={"plugin": plugin, "capability": capability})

    async def plugin_run_status(self) -> dict:
        return await self._request("GET", "/api/v1/plugins/run")

    # Plates (fork v2.4.2-mcp.13 and later).
    async def get_plates(self) -> dict:
        return await self._request("GET", "/api/v1/plates")

    async def create_plate(self, select: bool = True) -> dict:
        return await self._request("POST", "/api/v1/plates", json={"select": select})

    async def select_plate(self, index: int) -> dict:
        return await self._request("POST", f"/api/v1/plates/{index}/select")

    async def delete_plate(self, index: int) -> dict:
        return await self._request("DELETE", f"/api/v1/plates/{index}")

    async def set_object_plate(self, obj_id: int, plate: int, instance: int = 0) -> dict:
        return await self._request("POST", f"/api/v1/objects/{obj_id}/plate",
                                   json={"plate": plate, "instance": instance})

    async def rename_plate(self, index: int, name: str) -> dict:
        return await self._request("PUT", f"/api/v1/plates/{index}", json={"name": name})

    async def cut_object(self, obj_id: int, height_mm: float, keep: str, flip_lower: bool) -> dict:
        return await self._request("POST", f"/api/v1/objects/{obj_id}/cut",
                                   json={"height_mm": height_mm, "keep": keep, "flip_lower": flip_lower})

    async def add_modifier(self, obj_id: int, body: dict) -> dict:
        if body.get("config"):
            await self._check_object_changes(body["config"])
        return await self._request("POST", f"/api/v1/objects/{obj_id}/modifiers", json=body)

    async def remove_modifier(self, obj_id: int, index: int) -> dict:
        return await self._request("DELETE", f"/api/v1/objects/{obj_id}/modifiers/{index}")

    # OrcaSlicer 2.5 features, fork v2.5.4-mcp.25 and later.
    async def object_tool(self, obj_id: int, tool: str, body: dict | None = None) -> dict:
        # Repair and boolean run CGAL/mcut on the GUI thread; the fork holds the request up to 180 s.
        return await self._request("POST", f"/api/v1/objects/{obj_id}/{tool}", json=body or {}, timeout=190.0)

    async def add_part(self, obj_id: int, body: dict) -> dict:
        return await self._request("POST", f"/api/v1/objects/{obj_id}/parts", json=body)

    async def put_object_filament(self, obj_id: int, body: dict) -> dict:
        return await self._request("PUT", f"/api/v1/objects/{obj_id}/filament", json=body)

    async def remove_part(self, obj_id: int, index: int) -> dict:
        return await self._request("DELETE", f"/api/v1/objects/{obj_id}/parts/{index}")

    async def add_primitive(self, body: dict) -> dict:
        return await self._request("POST", "/api/v1/objects", json=body)

    async def align(self, object_ids: list[int], how: str) -> dict:
        return await self._request("POST", "/api/v1/align", json={"object_ids": object_ids, "how": how})

    async def put_plate(self, index: int, body: dict) -> dict:
        return await self._request("PUT", f"/api/v1/plates/{index}", json=body)

    async def order_plate(self, index: int, by: str, all_plates: bool) -> dict:
        return await self._request("POST", f"/api/v1/plates/{index}/order", json={"by": by, "all_plates": all_plates})

    async def add_filament(self, body: dict) -> dict:
        return await self._request("POST", "/api/v1/filaments", json=body)

    async def delete_filament(self, filament: int, replace_with: int | None) -> dict:
        body = {} if replace_with is None else {"replace_with": replace_with}
        return await self._request("DELETE", f"/api/v1/filaments/{filament}", json=body)

    async def paint(self, obj_id: int, body: dict) -> dict:
        return await self._request("POST", f"/api/v1/objects/{obj_id}/paint", json=body, timeout=130.0)

    async def texture(self, obj_id: int, body: dict) -> dict:
        # The bake refines and displaces the mesh on the GUI thread; the fork holds the request up to 300 s.
        return await self._request("POST", f"/api/v1/objects/{obj_id}/texture", json=body, timeout=310.0)

    async def publish_project(self, body: dict) -> dict:
        return await self._request("POST", "/api/v1/project/publish", json=body, timeout=130.0)

    async def get_layer_gcode(self) -> dict:
        return await self._request("GET", "/api/v1/plate/layer_gcode")

    async def put_layer_gcode(self, items: list[dict]) -> dict:
        """Custom G-code runs on the printer, so new custom text passes the same Preferences box as a
        *_gcode setting (see _judge_keys). Sending back a custom item already on the plate is allowed."""
        check_placeholders({f"items[{i}].gcode": it.get("gcode") for i, it in enumerate(items)})
        new = {it.get("gcode") for it in items if it.get("type") == "custom"}
        if new:
            have = {it.get("gcode") for it in (await self.get_layer_gcode()).get("items") or []
                    if it.get("type") == "custom"}
            if new - have:
                await self._judge_keys(["layer_gcode"])
        return await self._request("PUT", "/api/v1/plate/layer_gcode", json={"items": items})

    async def calibration(self, body: dict) -> dict:
        return await self._request("POST", "/api/v1/calibration", json=body)

    # Printer slots (CANVAS), fork v2.4.2-mcp.14 and later.
    def _slot_timeout(self) -> float:
        # A slot read holds an MQTT exchange of up to ~18 s; never undercut the user's setting.
        return max(self._cfg.timeout, 25.0)

    async def get_printer_slots(self) -> dict:
        return await self._request("GET", "/api/v1/printer/slots", timeout=self._slot_timeout())

    async def get_slot_mapping(self) -> dict:
        return await self._request("GET", "/api/v1/printer/slot_mapping", timeout=self._slot_timeout())

    # Bambu Lab printer status through OrcaSlicer's own connection (capability bambu_status).
    async def get_printer_status(self) -> dict:
        return await self._request("GET", "/api/v1/printer/status")

    # The printers OrcaSlicer's Device tab lists, and selecting one (capability printer_select).
    async def get_printer_devices(self) -> dict:
        return await self._request("GET", "/api/v1/printer/devices")

    async def select_printer_device(self, dev_id: str) -> dict:
        return await self._request("PUT", "/api/v1/printer/device", json={"id": dev_id})

    # Project files (fork v2.4.2-mcp.15 and later). Paths are on the OrcaSlicer host.
    async def get_project(self) -> dict:
        return await self._request("GET", "/api/v1/project")

    async def save_project(self, path: str | None = None, overwrite: bool = False) -> dict:
        # export_3mf renders a thumbnail per plate; the fork holds the request up to 120 s.
        return await self._request("POST", "/api/v1/project/save",
                                   json={"path": path, "overwrite": overwrite}, timeout=130.0)

    async def open_project(self, path: str | None = None, if_unsaved: str = "fail",
                           presets: str = "project", recent: int | None = None) -> dict:
        body: dict = {"if_unsaved": if_unsaved, "presets": presets}
        if recent is not None:
            body["recent"] = recent
        else:
            body["path"] = path
        return await self._request("POST", "/api/v1/project/open", json=body, timeout=130.0)

    async def new_project(self, if_unsaved: str = "fail", name: str | None = None) -> dict:
        body: dict = {"if_unsaved": if_unsaved}
        if name:
            body["name"] = name
        return await self._request("POST", "/api/v1/project/new", json=body, timeout=70.0)

    async def get_recent_projects(self) -> dict:
        return await self._request("GET", "/api/v1/project/recent")

    async def forget_recent_project(self, path: str | None = None, index: int | None = None,
                                    all: bool = False) -> dict:
        body: dict = {}
        if all:
            body["all"] = True
        elif path is not None:
            body["path"] = path
        elif index is not None:
            body["index"] = index
        return await self._request("DELETE", "/api/v1/project/recent", json=body)

    async def browse_projects(self, dir: str | None = None) -> dict:
        return await self._request("GET", "/api/v1/project/browse",
                                   params={"dir": dir} if dir else None, timeout=40.0)

    async def move_project_file(self, src: str, dst: str, overwrite: bool = False) -> dict:
        return await self._request("POST", "/api/v1/project/move",
                                   json={"from": src, "to": dst, "overwrite": overwrite}, timeout=70.0)

    async def delete_project_file(self, path: str) -> dict:
        return await self._request("DELETE", "/api/v1/project/file", json={"path": path}, timeout=40.0)

    async def put_slot_mapping(self, mapping: list[dict]) -> dict:
        return await self._request("PUT", "/api/v1/printer/slot_mapping", json={"mapping": mapping},
                                   timeout=self._slot_timeout())

    async def get_config(self, keys: list[str] | None, timeout: float | None = None) -> dict:
        # The fork's /config `keys` filter splits the RAW query string on ',' without
        # URL-decoding first, so httpx's percent-encoded comma (%2C) matches nothing and
        # returns {}. Rather than depend on that fragile path, fetch the full config
        # (~20KB on LAN) and filter locally — parser-independent. See test_client_config.
        data = await self._request("GET", "/api/v1/config", timeout=timeout)
        cfg = data.get("config", {})
        if keys:
            return {k: cfg[k] for k in keys if k in cfg}
        return cfg

    async def put_config(self, changes: dict, slot: int | None = None) -> dict:
        # slot (0-based) writes that slot's filament preset: PUT /config?slot=n on a build with the
        # filament_slots capability (an older build ignores the query, so the caller checks first).
        await self._guard_config(changes)
        params = {"slot": slot} if slot is not None else None
        try:
            return await self._request("PUT", "/api/v1/config", json=changes, params=params)
        except Validation as e:
            if (POLICY_TOKEN in (e.errors or {}).values()
                    and _BACKENDS.get(self._cfg.base_url) is None):
                # Whose policy refused it (the build's Preferences box, or the plugin, which has
                # none) decides the hint; one quick /status read records the backend.
                try:
                    await self._request("GET", "/api/v1/status", _count=False, timeout=_NOTE_TIMEOUT_S)
                except Exception:  # noqa: BLE001
                    pass
            raise

    async def restore_config(self, snapshot: dict) -> dict:
        """Write back values read with get_config earlier in the same call (compare_*
        resets and restores). They are the slicer's own current values, so the guard has
        nothing to judge, and skipping it keeps a restore from depending on one more GET."""
        return await self._request("PUT", "/api/v1/config", json=snapshot)

    async def slice(self) -> dict:
        return await self._request("POST", "/api/v1/slice")

    async def slice_status(self) -> dict:
        return await self._request("GET", "/api/v1/slice/status")

    async def cancel_slice(self) -> dict:
        return await self._request("POST", "/api/v1/slice/cancel")

    async def load_model(self, path: str) -> dict:
        # STEP tessellation can far exceed the default timeout (the fork holds
        # the request up to 120 s); give the read a matching allowance.
        return await self._request("POST", "/api/v1/model", json={"path": path},
                                   timeout=130.0)

    async def select_preset(self, ptype: str, name: str, slot: int | None = None) -> dict:
        body = {"type": ptype, "name": name}
        if slot is not None:
            body["slot"] = slot  # 0-based filament slot (fork build with per-slot select)
        return await self._request("PUT", "/api/v1/preset", json=body)

    async def save_preset(self, ptype: str, name: str, detach: bool = False, slot: int | None = None,
                          allow_temperature_pairs: bool = False) -> dict:
        body = {"type": ptype, "name": name, "detach": detach}
        if slot is not None:
            body["slot"] = slot  # 0-based: save from that slot's preset and move only that slot
        if allow_temperature_pairs:
            body["allow_temperature_pairs"] = True  # OrcaSlicer 2.5's temperature safety check: "Continue anyway"
        return await self._request("POST", "/api/v1/preset/save", json=body)

    async def get_filaments(self) -> dict:
        return await self._request("GET", "/api/v1/filaments")

    async def get_presets(self) -> dict:
        return await self._request("GET", "/api/v1/presets")

    async def get_preset_config(self, ptype: str, name: str) -> dict:
        # Fork builds before v2.4.2-mcp.10 return this unfiltered (printhost_apikey/user/password
        # included); later ones redact it too. This pass covers both.
        return redact_secrets(await self._request(
            "POST", "/api/v1/preset/config", json={"type": ptype, "name": name}))

    async def delete_preset(self, ptype: str, name: str) -> dict:
        return await self._request("DELETE", "/api/v1/preset", json={"type": ptype, "name": name})

    async def set_layer_height(self, obj_id: int, mode: str, quality: float = 0.5) -> dict:
        body = {"mode": mode}
        if mode == "adaptive":
            body["quality"] = quality
        return await self._request("PUT", f"/api/v1/objects/{obj_id}/layer_height", json=body)

    async def set_height_range(self, obj_id: int, min_z: float | None = None,
                               max_z: float | None = None, layer_height: float | None = None,
                               clear: bool = False) -> dict:
        body = {"clear": True} if clear else {"min_z": min_z, "max_z": max_z, "layer_height": layer_height}
        return await self._request("PUT", f"/api/v1/objects/{obj_id}/height_range", json=body)

    async def get_gcode(self) -> bytes:
        mark_reached()
        return (await self._send("GET", "/api/v1/gcode")).content

    async def get_plate_render(self, view: str = "editor", angle: str = "iso",
                               width: int = 800, height: int = 600,
                               frame: str | None = None, camera: dict | None = None) -> bytes:
        params: dict[str, str | int | float] = {
            "view": view, "angle": angle, "width": width, "height": height}
        if frame is not None:
            params["frame"] = frame
        params.update(camera or {})
        mark_reached()
        return (await self._send("GET", "/api/v1/plate/render", params=params)).content

    def _ws_url(self) -> str:
        base = self._cfg.base_url
        ws = base.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
        return f"{ws}/api/v1/events?token={self._cfg.token}"

    async def collect_events(self, seconds: float, stop_on: set[str] | None = None) -> list[dict]:
        events: list[dict] = []
        deadline = asyncio.get_event_loop().time() + seconds
        try:
            mark_reached()
            async with websockets.connect(self._ws_url()) as ws:
                while True:
                    remaining = deadline - asyncio.get_event_loop().time()
                    if remaining <= 0:
                        break
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
                    except asyncio.TimeoutError:
                        break
                    try:
                        evt = json.loads(raw)
                    except (ValueError, TypeError):
                        continue
                    if not isinstance(evt, dict):
                        continue
                    events.append(evt)
                    if stop_on and evt.get("event") in stop_on:
                        break
        except Exception:
            # A closed/failed WS (e.g. bad token) just yields what we have.
            pass
        return events
