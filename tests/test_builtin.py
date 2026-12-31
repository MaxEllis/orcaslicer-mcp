"""compare_slices and describe_plate on OrcaSlicer's own MCP server (builtin.py), against a fake of it."""
import json
import lzma
from pathlib import Path

import httpx, respx
import orcaslicer_mcp.server as srv
from orcaslicer_mcp import builtin

URL = "http://127.0.0.1:13619/mcp"
CUBE = lzma.open(Path(__file__).parent / "fixtures" / "cube_flat.gcode.xz", "rb").read()


class FakeOrca:
    """The handful of tools the two tools call, over a process preset with one saved value per key."""

    def __init__(self):
        self.saved = {"layer_height": "0.2", "wall_loops": "3", "spiral_mode": "0"}
        self.now = dict(self.saved, wall_loops="2")  # the user's own unsaved edit
        self.calls: list[tuple[str, dict]] = []
        self.sliced = False
        self.lose_slice_reply = False
        self.slow_job = False
        self.notice = False  # an OK-only dialog is open, as after a slice with warnings
        self.question = False  # a Yes/No dialog is open
        self.objects = [{"id": 5, "index": 0, "name": "cube.stl", "instances": [{"offset": [1, 2, 3], "rotation_deg": [90, 0, 0]}],
                         "bbox": {"min": [0, 0, 0], "max": [20, 20, 20], "size": [20, 20, 20]}}]
        self.plates = 1
        self.presets = ["Q", "mine"]
        self.colours = ["#fff"]
        self.path = ""

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer tok"
        body = json.loads(request.content)
        name, args = body["params"]["name"], body["params"]["arguments"]
        self.calls.append((name, args))
        try:
            if (self.notice or self.question) and name not in ("app_state", "dialog_answer"):
                raise RuntimeError("A modal dialog is open; answer it first (widget_list, dialog_answer)")
            reply, error = getattr(self, name)(args), False
        except RuntimeError as e:
            reply, error = str(e), True
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {
            "isError": error, "content": [{"type": "text", "text": text}]}})

    def app_state(self, a):
        return {"tab": "prepare", "notifications": [], "version": "02.08.01.55", "objects": 1, "slicing": False,
                "presets": {"printer": "P", "process": "Q", "filaments": ["F"]},
                "project": {"name": "p", "path": self.path, "dirty": not self.path},
                "dialogs": [{"buttons": [{"label": "OK"}]}] if self.notice else
                [{"message": "Restore them?", "buttons": [{"label": "Yes"}, {"label": "No"}]}] if self.question else []}

    def project_import(self, a):
        self.objects.append({"id": 6, "index": 1, "name": Path(a["paths"][0]).name, "instances": [{}]})
        return {"added": 1, "names": [o["name"] for o in self.objects], "objects": len(self.objects)}

    def object_delete(self, a):
        self.objects = [o for o in self.objects if o["id"] not in a["object_ids"]]
        return {"object_count": len(self.objects)}

    def object_set_instances(self, a):
        return {"count": 2}

    def object_transform(self, a):
        return {"offset": [9, 9, 9], "scale": a.get("scale", [1, 1, 1]), "plate": a.get("plate", 0)}

    def object_arrange(self, a):
        return {"off_plate": [], "plates": self.plates}

    def object_auto_orient(self, a):
        return {"rotations": [{"object": 0, "rotation_deg": [180, 0, 0]}], "ids": a["object_ids"]}

    def plate_add(self, a):
        self.plates += 1
        return {"plate": self.plates - 1, "current": self.plates - 1, "plates": [{}] * self.plates}

    def plate_select(self, a):
        return {"plate": a["plate"]}

    def plate_delete(self, a):
        self.plates -= 1
        return {"current": 0, "plates": [{}] * self.plates}

    def plate_rename(self, a):
        return {"name": a["name"]}

    def preset_list(self, a):
        return {"items": [{"name": n, "system": n == "Q"} for n in self.presets] if a["type"] == "process" else []}

    def preset_select(self, a):
        if a.get("preset_changes") != "discard" and "filament_slot" not in a:
            return {"status": "blocked_by_dialog", "job": "j9", "dialogs": [{"message": "Keep changes?"}]}
        return {"selected": a["name"]}

    def preset_save(self, a):
        self.presets.append(a["name"])
        return {"name": a["name"]}

    def preset_delete(self, a):
        self.presets.remove(a["name"])
        return {}

    def filament_list(self, a):
        return {"filaments": [{"filament_slot": i + 1, "preset": "F", "type": "PLA", "colour": c}
                              for i, c in enumerate(self.colours)]}

    def filament_add(self, a):
        self.colours.append("#000000")
        return {"filament_slot": len(self.colours)}

    def filament_set_colour(self, a):
        self.colours[a["filament_slot"] - 1] = a["colour"]
        return {}

    def filament_delete(self, a):
        del self.colours[a["filament_slot"] - 1]
        return {}

    def project_save(self, a):
        self.path = a.get("path", self.path)
        return {"path": self.path, "bytes": 9}

    def project_new(self, a):
        self.path, self.objects = "", []
        return {"objects": 0, "plates": 1}

    def settings_list(self, a):
        values = self.now if a["type"] == "process" else {"machine_start_gcode": "G28"} if a["type"] == "printer" else {}
        return {"items": [{"key": k, "value": v} for k, v in (self.saved if a.get("preset") else values).items()]}

    def job_cancel(self, a):
        return {"was_running": False}

    def view_set(self, a):
        return {"tab": a["tab"]}

    def settings_get(self, a):
        if a.get("compare") == ":saved":
            return {"items": [{"key": k, "value": v, "other": self.saved[k]}
                              for k, v in self.now.items() if v != self.saved[k]]}
        return {"items": [{"key": k, "type": "process", "value": self.now[k]} for k in a["keys"] if k in self.now],
                "unknown_keys": [k for k in a["keys"] if k not in self.now]}

    def settings_set(self, a):
        if a.get("target") == "object":
            return {"applied": a["values"]}
        if a["values"].get("spiral_mode"):
            return {"status": "blocked_by_dialog", "job": "j9", "dialogs": [{"message": "Change these\nsettings?"}]}
        for k, v in a["values"].items():
            self.now[k] = self.saved[k] if v is None else str(v)
        self.sliced = False
        return {"applied": a["values"]}

    def dialog_answer(self, a):
        self.notice = False
        return {"closed": True}

    def app_wait(self, a):
        if a.get("for") == "job" and a.get("job") == "j1":
            return self._slice_reply()
        return {"satisfied": True}

    def _slice_reply(self):
        fast = self.now["layer_height"] != "0.2"
        return {"status": "done", "plates": [{"outcome": "ok", "time_s": 600 if fast else 1200, "filament_g": 10.0}],
                "notifications": [{"level": "warning", "text": "Warning:\nfloating cantilever"}] if fast else []}

    def plate_slice(self, a):
        self.sliced = True
        if self.lose_slice_reply:
            raise RuntimeError("Part of this call already ran, but the UI thread then did not run its next step")
        if self.slow_job:
            return {"status": "running", "job": "j1"}
        return self._slice_reply()

    def plate_slice_stats(self, a):
        if not self.sliced:
            raise RuntimeError("Plate 0 has no up-to-date slice; plate_slice {\"plates\": 0} first")
        return {"summary": {"time_s": 1200, "filament_g": 10.0}, "features": {"Outer wall": {"time_s": 5}}}

    def project_export(self, a):
        if not self.sliced:
            raise RuntimeError('The plate is not sliced. Slice it first.\n{"code":"plate_not_sliced"}')
        Path(a["path"]).write_bytes(CUBE)
        return {"export": "ok", "path": a["path"]}

    def object_list(self, a):
        if a.get("detail"):
            return {"plates": [{"index": 0, "objects": self.objects}]}
        return {"plates": [{"objects": [{"name": "cube.stl", "instances": [0, 1]}]}]}

    def plate_list(self, a):
        return {"items": [{"index": 0, "current": True, "sliced": self.sliced, "curr_bed_type": "Textured PEI Plate", "print_sequence": "by layer",
                           "spiral_mode": False}]}


def _fake(monkeypatch) -> FakeOrca:
    monkeypatch.setenv("ORCA_BACKEND", "builtin")
    monkeypatch.setenv("ORCA_MCP_URL", URL); monkeypatch.setenv("ORCA_MCP_TOKEN", "tok")
    srv._DESCRIBE_CACHE.clear()
    orca = FakeOrca()
    respx.post(URL).mock(side_effect=orca.handle)
    return orca


VARIANTS = [{"name": "now", "changes": {}}, {"name": "draft", "changes": {"layer_height": 0.28}}]


@respx.mock
async def test_compare_slices_and_the_users_own_edit_survives(monkeypatch):
    orca = _fake(monkeypatch)
    out = await srv.compare_slices(VARIANTS)
    assert out["recommended"] is None and out["tradeoff"]["fastest"] == "draft"  # draft is faster but warns
    assert out["variants"][1]["warnings"] == ["Warning: floating cantilever"]
    assert out["restored"] is True
    assert orca.now == {"layer_height": "0.2", "wall_loops": "2", "spiral_mode": "0"}


@respx.mock
async def test_compare_slices_reports_a_setting_that_asks_and_an_unknown_one(monkeypatch):
    orca = _fake(monkeypatch)
    out = await srv.compare_slices([VARIANTS[0], {"name": "vase", "changes": {"spiral_mode": True}},
                                    {"name": "typo", "changes": {"layer_hieght": 0.3}}])
    by = {v["name"]: v for v in out["variants"]}
    assert by["vase"]["error"] == "needs_an_answer: Change these settings?"
    assert ("dialog_answer", {"button": "cancel"}) in orca.calls
    assert by["typo"]["error"] == "invalid_keys" and "time" in by["now"]


@respx.mock
async def test_compare_slices_waits_for_a_job_and_reads_a_lost_reply_from_the_stats(monkeypatch):
    orca = _fake(monkeypatch)
    orca.slow_job = True
    assert (await srv.compare_slices(VARIANTS))["variants"][1]["time"]["min"] == 10
    orca.slow_job, orca.lose_slice_reply = False, True
    out = await srv.compare_slices(VARIANTS, detail=True)
    assert out["variants"][0]["time"]["min"] == 20 and out["variants"][0]["roles"] == {"Outer wall": {"time_s": 5}}


@respx.mock
async def test_describe_plate_reads_the_exported_gcode(monkeypatch):
    orca = _fake(monkeypatch)
    assert (await srv.describe_plate())["error"] == "not_sliced"
    orca.sliced = True
    out = await srv.describe_plate()
    (o,) = out["objects"]
    assert o["name"] == "cube.stl" and o["copies"] == 2 and o["orientation"]["class"] == "flat"
    assert out["settings_check"]["differ"] == [{"key": "layer_height", "sliced": "0.6", "now": "0.2"}]
    path = next(a["path"] for n, a in orca.calls if n == "project_export")
    assert not Path(path).exists()  # the temporary file is gone


def test_trim_variants_and_find(monkeypatch, tmp_path):
    assert builtin.trim_variants({"nozzle_temperature": "220,220,220", "layer_height": "0.2"},
                                 {"nozzle_temperature": "220", "layer_height": "0.2"}) == \
        {"nozzle_temperature": "220", "layer_height": "0.2"}
    monkeypatch.delenv("ORCA_MCP_URL", raising=False); monkeypatch.delenv("ORCA_MCP_TOKEN", raising=False)
    monkeypatch.setenv("ORCA_DATADIR", str(tmp_path))
    (tmp_path / "mcp").mkdir()
    (tmp_path / "mcp" / "server.json").write_text(json.dumps({"url": URL, "token": "t", "pid": 0}))
    assert builtin.find() == (URL, "t")


@respx.mock
async def test_the_existing_tools_run_on_the_builtin_server(monkeypatch):
    orca = _fake(monkeypatch)
    status = await srv.get_status()
    assert status["backend"] == "builtin" and status["modified"]["print"] == ["wall_loops"]
    assert (await srv.get_config(keys=["layer_height", "curr_bed_type"]))["config"] == {
        "layer_height": "0.2", "curr_bed_type": "Textured PEI Plate"}
    out = await srv.apply_and_slice(changes={"layer_height": 0.28})
    assert out["applied"] == ["layer_height"] and out["result"]["stats"]["estimated_time_seconds"] == 1200
    assert (await srv.get_slice_breakdown())["roles"][0]["role"] == "Outer wall"
    assert (await srv.set_config(changes={"layer_height": None}))["reverted"] == ["layer_height"]
    assert orca.now["layer_height"] == "0.2" and orca.now["wall_loops"] == "2"
    assert "not available" in (await srv.list_recent_projects())["error"]


@respx.mock
async def test_set_config_keeps_the_lock_and_backs_out_of_a_question(monkeypatch):
    orca = _fake(monkeypatch)
    assert (await srv.set_config(changes={"machine_start_gcode": "M999"}))["error"].startswith("blocked_by_local_policy")
    assert (await srv.set_config(changes={"nope": 1}))["errors"] == {"nope": "unknown_key"}
    out = await srv.set_config(changes={"spiral_mode": True})
    assert out["error"].startswith("needs_an_answer") and ("dialog_answer", {"button": "cancel"}) in orca.calls
    assert not any(n == "settings_set" and "machine_start_gcode" in a["values"] for n, a in orca.calls)


@respx.mock
async def test_a_notice_with_only_ok_is_closed_and_the_call_goes_on(monkeypatch):
    orca = _fake(monkeypatch)
    orca.sliced = orca.notice = True
    assert (await srv.get_gcode())["bytes"] == len(CUBE)
    assert ("dialog_answer", {"button": "OK"}) in orca.calls


@respx.mock
async def test_models_and_plates_on_the_builtin_server(monkeypatch):
    orca = _fake(monkeypatch)
    (o,) = (await srv.list_objects())["objects"]
    assert o["id"] == 5 and o["bbox_max"] == [20, 20, 20] and round(o["transform"]["rotation"][0]) == 90
    assert (await srv.load_model("/m/tee.stl"))["object_count"] == 2
    assert (await srv.duplicate_object(5))["instances"] == 2
    await srv.transform_object(5, translate=[1, 0, 0], scale=[2, 2, 2])
    moves = [a for n, a in orca.calls if n == "object_transform"]
    assert moves[0]["translate"][:2] == [1, 0] and moves[1] == {"object_id": 5, "scale": [2, 2, 2], "mode": "absolute"}
    assert (await srv.auto_orient())["started"] and orca.calls[-1][1] == {"object_ids": [5, 6]}
    assert (await srv.arrange_plate())["started"] and (await srv.get_job_status()) == {"idle": True}
    assert (await srv.add_plate(select=False)) == {"index": 1, "count": 2, "current": 0}
    assert (await srv.move_object_to_plate(6, 1))["plate"] == 1
    assert (await srv.rename_plate(1, "two"))["name"] == "two"
    plates = await srv.list_plates()
    assert plates["current"] == 0 and plates["plates"][0]["objects"][0] == {"id": 5, "name": "cube.stl"}
    assert (await srv.delete_plate(1))["count"] == 1
    assert (await srv.delete_object(6))["object_count"] == 1


@respx.mock
async def test_presets_on_the_builtin_server(monkeypatch):
    orca = _fake(monkeypatch)
    assert (await srv.list_presets(type="print")) == {
        "print": [{"name": "Q", "system": True, "visible": True, "selected": True},
                  {"name": "mine", "system": False, "visible": True, "selected": False}], "hidden_system": 0}
    assert (await srv.select_preset("print", "mine"))["selected"]
    assert orca.calls[-1][1]["preset_changes"] == "discard"
    assert (await srv.select_preset("filament", "F", slot=1))["selected"] and orca.calls[-1][1]["filament_slot"] == 1
    assert (await srv.save_preset("print", "draft"))["saved"] and "draft" in orca.presets
    assert (await srv.delete_preset("print", "Q"))["error"].startswith("preset_selected")
    assert (await srv.delete_preset("print", "draft"))["deleted"] and "draft" not in orca.presets


@respx.mock
async def test_a_question_left_open_in_the_window_is_reported_not_answered(monkeypatch):
    orca = _fake(monkeypatch)
    orca.question = True
    out = await srv.list_plates()
    assert "waiting for an answer in its window: Restore them?" in out["error"]
    assert not any(n == "dialog_answer" for n, _ in orca.calls)


@respx.mock
async def test_project_filament_slots_and_object_settings_on_the_builtin_server(monkeypatch):
    orca = _fake(monkeypatch)
    assert (await srv.get_project())["saved"] is False
    assert (await srv.save_project())["error"].startswith("path_required")
    assert "unsaved" in (await srv.new_project())["error"]
    assert (await srv.save_project("/p/a.3mf"))["path"] == "/p/a.3mf" and (await srv.get_project())["saved"]
    assert (await srv.new_project())["created"]
    assert "not available" in (await srv.open_project("/p/a.3mf"))["error"]
    out = await srv.add_filament(colour="#FF0000")
    assert out["filament"] == 2 and out["filaments"][1]["colour"] == "#FF0000"
    assert (await srv.remove_filament(2))["count"] == 1
    assert (await srv.set_object_config(5, {"wall_loops": 4}))["applied"] == ["wall_loops"]
    assert orca.calls[-1] == ("settings_set", {"target": "object", "object_id": 5, "values": {"wall_loops": 4}})
    assert (await srv.set_object_config(5, {"post_process": "x"}))["error"].startswith("blocked_by_local_policy")
