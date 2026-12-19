"""cut_object, modifiers, plate names, per-layer G-code, calibration tests and the free render camera."""
import json
import httpx, respx
import pytest
import orcaslicer_mcp.server as srv

F = "http://x:13130"
U = f"{F}/api/v1"
CAPS = ("object_cut", "modifiers", "plate_name", "layer_gcode", "calibration", "render_camera")


def _env(m, caps=CAPS, backend="build", sensitive_ok=False):
    m.setenv("ORCA_API_TOKEN", "tok"); m.setenv("ORCA_API_URL", F)
    respx.get(f"{U}/status").mock(return_value=httpx.Response(200, json={
        "backend": backend, "capabilities": list(caps), "sensitive_keys_allowed": sensitive_ok,
        "presets": {"printer": "p", "print": "p", "filaments": ["f"]}}))
    respx.post(f"{U}/activity/note").mock(return_value=httpx.Response(200, json={}))
    respx.get(f"{U}/config").mock(return_value=httpx.Response(200, json={"config": {"print_sequence": "by layer"}}))


@respx.mock
async def test_cut_object_sends_the_cut(monkeypatch):
    _env(monkeypatch)
    route = respx.post(f"{U}/objects/3/cut").mock(return_value=httpx.Response(200, json={"objects": [4, 5]}))
    out = await srv.cut_object(3, 20.0)
    assert out == {"objects": [4, 5]}
    assert json.loads(route.calls.last.request.content) == {"height_mm": 20.0, "keep": "both", "flip_lower": False}


@respx.mock
async def test_new_tools_refuse_on_an_older_build_before_sending(monkeypatch):
    _env(monkeypatch, caps=())
    cut = respx.post(f"{U}/objects/3/cut").mock(return_value=httpx.Response(200, json={}))
    out = await srv.cut_object(3, 20.0)
    assert "capability 'object_cut'" in out["error"] and not cut.called
    for call in (srv.rename_plate(0, "a"), srv.get_layer_gcode(), srv.remove_modifier(1, 0),
                 srv.run_calibration("flow_rate", flow_pass=1)):
        assert "not available on this OrcaSlicer build" in (await call)["error"]


@respx.mock
async def test_new_tools_on_the_plugin_say_how_to_do_it_by_hand(monkeypatch):
    _env(monkeypatch, caps=(), backend="plugin")
    out = await srv.rename_plate(0, "Lids")
    assert "not_available_in_plugin" in out["error"] and "double-click" in out["by_hand"]


@respx.mock
async def test_add_modifier_checks_its_settings_like_set_object_config(monkeypatch):
    _env(monkeypatch)
    route = respx.post(f"{U}/objects/2/modifiers").mock(return_value=httpx.Response(200, json={"index": 0}))
    out = await srv.add_modifier(2, "cylinder", [8, 0, 12], {"wall_loops": 6}, center_mm=[100, 100, 6])
    assert out == {"index": 0}
    assert json.loads(route.calls.last.request.content) == {
        "shape": "cylinder", "size_mm": [8, 0, 12], "config": {"wall_loops": 6}, "center_mm": [100, 100, 6]}
    blocked = await srv.add_modifier(2, "box", [5, 5, 5], {"machine_start_gcode": "G28"})
    assert "error" in blocked and route.call_count == 1


@respx.mock
async def test_set_layer_gcode_validates_items_before_sending(monkeypatch):
    _env(monkeypatch)
    put = respx.put(f"{U}/plate/layer_gcode").mock(return_value=httpx.Response(200, json={"items": []}))
    for bad in ([{"type": "pause"}], [{"z_mm": 3, "type": "color_change"}], [{"z_mm": 3, "type": "custom"}],
                [{"z_mm": 3, "type": "explode"}]):
        assert (await srv.set_layer_gcode(bad))["error"] == "invalid_item"
    assert not put.called
    out = await srv.set_layer_gcode([{"z_mm": 4.2, "type": "pause"}, {"z_mm": 10, "type": "color_change", "filament": 2}])
    assert out == {"items": []}
    assert json.loads(put.calls.last.request.content)["items"][1] == {"z_mm": 10, "type": "color_change", "filament": 2}


@respx.mock
async def test_new_custom_layer_gcode_needs_the_preferences_box_but_a_kept_one_does_not(monkeypatch):
    _env(monkeypatch)
    have = {"items": [{"z_mm": 6, "type": "custom", "gcode": "M117 magnets"}]}
    respx.get(f"{U}/plate/layer_gcode").mock(return_value=httpx.Response(200, json=have))
    put = respx.put(f"{U}/plate/layer_gcode").mock(return_value=httpx.Response(200, json=have))
    out = await srv.set_layer_gcode([{"z_mm": 6, "type": "custom", "gcode": "M117 magnets"}, {"z_mm": 9, "type": "pause"}])
    assert "error" not in out and put.call_count == 1
    out = await srv.set_layer_gcode([{"z_mm": 6, "type": "custom", "gcode": "M104 S300"}])
    assert "error" in out and put.call_count == 1


@respx.mock
async def test_new_custom_layer_gcode_passes_when_the_box_is_ticked(monkeypatch):
    _env(monkeypatch, sensitive_ok=True)
    respx.get(f"{U}/plate/layer_gcode").mock(return_value=httpx.Response(200, json={"items": []}))
    put = respx.put(f"{U}/plate/layer_gcode").mock(return_value=httpx.Response(200, json={"items": []}))
    await srv.set_layer_gcode([{"z_mm": 6, "type": "custom", "gcode": "M117 magnets"}])
    assert put.called


@respx.mock
async def test_run_calibration_needs_its_values_and_passes_them_on(monkeypatch):
    _env(monkeypatch)
    route = respx.post(f"{U}/calibration").mock(return_value=httpx.Response(200, json={"ok": True}))
    assert (await srv.run_calibration("flow_rate"))["error"] == "missing_argument"
    assert (await srv.run_calibration("pressure_advance", start=0))["error"] == "missing_argument"
    assert not route.called
    await srv.run_calibration("pressure_advance", start=0, end=0.08, step=0.005, method="pattern")
    assert json.loads(route.calls.last.request.content) == {
        "test": "pressure_advance", "if_unsaved": "fail", "start": 0, "end": 0.08, "step": 0.005, "method": "pattern"}
    await srv.run_calibration("flow_rate", flow_pass=2, if_unsaved="discard")
    assert json.loads(route.calls.last.request.content) == {"test": "flow_rate", "if_unsaved": "discard", "pass": 2}


@respx.mock
async def test_render_camera_is_sent_and_gated_only_when_used(monkeypatch):
    _env(monkeypatch, caps=())
    route = respx.get(f"{U}/plate/render").mock(return_value=httpx.Response(200, content=b"\x89PNG"))
    await srv.render_plate()
    assert "yaw" not in route.calls.last.request.url.params
    out = await srv.render_plate(yaw=30)
    assert "render_camera" in out["error"] and route.call_count == 1


@respx.mock
async def test_render_camera_params_reach_the_route(monkeypatch):
    _env(monkeypatch)
    route = respx.get(f"{U}/plate/render").mock(return_value=httpx.Response(200, content=b"\x89PNG"))
    await srv.render_plate(yaw=30, pitch=-10, zoom=2)
    p = route.calls.last.request.url.params
    assert (p["yaw"], p["pitch"], p["zoom"]) == ("30", "-10", "2")


@respx.mock
async def test_set_layer_gcode_warns_when_printing_by_object(monkeypatch):
    _env(monkeypatch)
    respx.get(f"{U}/config").mock(return_value=httpx.Response(200, json={"config": {"print_sequence": "by object"}}))
    respx.put(f"{U}/plate/layer_gcode").mock(return_value=httpx.Response(200, json={"items": []}))
    out = await srv.set_layer_gcode([{"z_mm": 4.2, "type": "pause"}])
    assert "by object" in out["warnings"][0]
    assert "warnings" not in await srv.set_layer_gcode([])
