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

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer tok"
        body = json.loads(request.content)
        name, args = body["params"]["name"], body["params"]["arguments"]
        self.calls.append((name, args))
        try:
            if self.notice and name not in ("app_state", "dialog_answer"):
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
                "dialogs": [{"buttons": [{"label": "OK"}]}] if self.notice else []}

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
        return {"plates": [{"objects": [{"name": "cube.stl", "instances": [0, 1]}]}]}

    def plate_list(self, a):
        return {"items": [{"current": True, "sliced": self.sliced, "curr_bed_type": "Textured PEI Plate", "print_sequence": "by layer",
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
    assert "not available" in (await srv.list_plates())["error"]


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
