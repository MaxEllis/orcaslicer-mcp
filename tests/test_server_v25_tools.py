"""The OrcaSlicer 2.5 tools: object tools, parts, align, plate settings, filaments, paint, texture, publish
and the X-ray, section and belt render views."""
import json
import httpx, respx
import orcaslicer_mcp.server as srv

F = "http://x:13130"
U = f"{F}/api/v1"
CAPS = ("object_tools", "parts", "align", "plate_settings", "filament_add", "mixed_filaments", "paint",
        "texture_displacement", "publish_3mf", "render_xray", "render_section", "render_belt")


def _env(m, caps=CAPS, backend="build"):
    m.setenv("ORCA_API_TOKEN", "tok"); m.setenv("ORCA_API_URL", F)
    respx.get(f"{U}/status").mock(return_value=httpx.Response(200, json={
        "backend": backend, "capabilities": list(caps), "presets": {"printer": "p", "print": "p", "filaments": ["f"]}}))
    respx.post(f"{U}/activity/note").mock(return_value=httpx.Response(200, json={}))


def _body(route):
    return json.loads(route.calls.last.request.content)


@respx.mock
async def test_every_new_tool_refuses_on_an_older_build_before_sending(monkeypatch):
    _env(monkeypatch, caps=())
    sent = respx.route(method__in=["POST", "PUT", "DELETE"], path__regex=r"^/api/v1/(objects|align|plates|filaments|project)")
    calls = (srv.object_tool(1, "drop"), srv.mesh_boolean(1, 2, "union"), srv.add_part(1, "box", [1, 1, 1]),
             srv.remove_part(1, 1), srv.add_primitive("box", [5, 5, 5]), srv.align_objects([1, 2], "x_min"),
             srv.set_plate_settings(0, print_sequence="by object"), srv.order_objects(0, "name"),
             srv.add_filament(), srv.add_mixed_filament([1, 2]), srv.remove_filament(2),
             srv.paint_object(1, "support"), srv.texture_object(1, "/t.png"), srv.publish_project("/o.3mf"))
    for call in calls:
        out = await call
        assert "fork v2.5.4-mcp.25 or later" in out["error"], out
    assert not sent.called


@respx.mock
async def test_on_the_plugin_they_say_how_to_do_it_by_hand(monkeypatch):
    _env(monkeypatch, caps=(), backend="plugin")
    out = await srv.mesh_boolean(1, 2, "difference")
    assert "not_available_in_plugin" in out["error"] and "Mesh boolean" in out["by_hand"]


@respx.mock
async def test_object_tool_sends_the_action_and_only_lay_flat_takes_a_normal(monkeypatch):
    _env(monkeypatch)
    lay = respx.post(f"{U}/objects/3/lay_flat").mock(return_value=httpx.Response(200, json={"laid": True}))
    drop = respx.post(f"{U}/objects/3/drop").mock(return_value=httpx.Response(200, json={"done": True}))
    assert await srv.object_tool(3, "lay_flat", normal=[0, 1, 0]) == {"laid": True}
    assert _body(lay) == {"normal": [0, 1, 0]}
    await srv.object_tool(3, "drop", normal=[0, 1, 0])
    assert _body(drop) == {}


@respx.mock
async def test_mesh_boolean_and_parts(monkeypatch):
    _env(monkeypatch)
    b = respx.post(f"{U}/objects/3/boolean").mock(return_value=httpx.Response(200, json={"done": True}))
    await srv.mesh_boolean(3, 4, "difference")
    assert _body(b) == {"op": "difference", "tool_id": 4, "keep_tool": False}
    p = respx.post(f"{U}/objects/3/parts").mock(return_value=httpx.Response(200, json={"parts": []}))
    await srv.add_part(3, "cylinder", [5, 0, 30], type="negative", center_mm=[100, 100, 10])
    assert _body(p) == {"shape": "cylinder", "size_mm": [5, 0, 30], "type": "negative", "center_mm": [100, 100, 10]}
    d = respx.delete(f"{U}/objects/3/parts/1").mock(return_value=httpx.Response(200, json={"removed": True}))
    assert await srv.remove_part(3, 1) == {"removed": True} and d.called
    prim = respx.post(f"{U}/objects").mock(return_value=httpx.Response(200, json={"id": 9}))
    await srv.add_primitive("sphere", [20, 20, 20], name="ball")
    assert _body(prim) == {"shape": "sphere", "size_mm": [20, 20, 20], "name": "ball"}


@respx.mock
async def test_assign_filament_to_an_object_or_one_part(monkeypatch):
    _env(monkeypatch, caps=("object_filament",))
    r = respx.put(f"{U}/objects/3/filament").mock(return_value=httpx.Response(200, json={"changed": True}))
    assert await srv.assign_filament(3, 2) == {"changed": True}
    assert _body(r) == {"filament": 2}
    await srv.assign_filament(3, 0, part=1)
    assert _body(r) == {"filament": 0, "part": 1}
    assert (await srv.assign_filament(3, 0))["error"] == "bad_filament" and r.call_count == 2


@respx.mock
async def test_assign_filament_refusal_keeps_the_parts_and_an_older_build_is_named(monkeypatch):
    _env(monkeypatch, caps=("object_filament",))
    parts = [{"index": 0, "name": "lid", "filament": 1}]
    r = respx.put(f"{U}/objects/3/filament").mock(return_value=httpx.Response(422, json={"error": "unknown_part", "parts": parts}))
    assert (await srv.assign_filament(3, 2, part=5))["parts"] == parts
    _env(monkeypatch)
    out = await srv.assign_filament(3, 2)
    assert "fork v2.5.4-mcp.26 or later" in out["error"] and r.call_count == 1


@respx.mock
async def test_plate_settings_map_default_to_null(monkeypatch):
    _env(monkeypatch)
    r = respx.put(f"{U}/plates/1").mock(return_value=httpx.Response(200, json={"changed": True}))
    await srv.set_plate_settings(1, bed_type="default", print_sequence="by object", spiral_vase="on",
                                 first_layer_filament_order=[])
    assert _body(r) == {"bed_type": None, "print_sequence": "by object", "spiral_vase": True,
                        "first_layer_filament_order": None}
    out = await srv.set_plate_settings(1)
    assert out["error"] == "nothing_to_change" and r.call_count == 1
    o = respx.post(f"{U}/plates/0/order").mock(return_value=httpx.Response(200, json={"ordered": True}))
    await srv.order_objects(0, "height", all_plates=True)
    assert _body(o) == {"by": "height", "all_plates": True}


@respx.mock
async def test_filament_slots(monkeypatch):
    _env(monkeypatch)
    add = respx.post(f"{U}/filaments").mock(return_value=httpx.Response(200, json={"slot": 3}))
    await srv.add_filament(preset="Generic PLA", colour="#FF0000")
    assert _body(add) == {"preset": "Generic PLA", "colour": "#FF0000"}
    await srv.add_mixed_filament([1, 2], ratios=[70, 30])
    assert _body(add) == {"mixed": {"components": [1, 2], "ratios": [70, 30]}}
    rm = respx.delete(f"{U}/filaments/3").mock(return_value=httpx.Response(200, json={"removed": True}))
    await srv.remove_filament(3, replace_with=1)
    assert _body(rm) == {"replace_with": 1}


@respx.mock
async def test_paint_and_texture_send_the_face_filter(monkeypatch):
    _env(monkeypatch)
    p = respx.post(f"{U}/objects/2/paint").mock(return_value=httpx.Response(200, json={"faces": 40}))
    await srv.paint_object(2, "support", state="block", faces="overhangs", overhang_angle=50, z_max_mm=10)
    assert _body(p) == {"what": "support", "state": "block", "faces": "overhangs", "overhang_angle": 50, "z_max_mm": 10}
    t = respx.post(f"{U}/objects/2/texture").mock(return_value=httpx.Response(200, json={"textured": True}))
    await srv.texture_object(2, "/k.png", depth_mm=0.6)
    assert _body(t) == {"image": "/k.png", "depth_mm": 0.6, "tile_mm": 12.5, "invert": False, "faces": "sides"}


@respx.mock
async def test_publish_keeps_the_save_errors(monkeypatch):
    _env(monkeypatch)
    r = respx.post(f"{U}/project/publish").mock(return_value=httpx.Response(
        409, json={"error": "exists", "detail": "a file is already there; pass overwrite:true to replace it"}))
    out = await srv.publish_project("/o.3mf")
    assert _body(r) == {"path": "/o.3mf", "require_filament_types": True, "overwrite": False}
    assert "exists" in json.dumps(out) and "overwrite" in json.dumps(out)


@respx.mock
async def test_render_views_are_sent_and_gated(monkeypatch):
    _env(monkeypatch)
    r = respx.get(f"{U}/plate/render").mock(return_value=httpx.Response(200, content=b"\x89PNG"))
    await srv.render_plate(xray=True)
    assert r.calls.last.request.url.params["xray"] == "1"
    await srv.render_plate(section_axis="x", section_mm=12.5)
    p = r.calls.last.request.url.params
    assert (p["section_axis"], p["section_mm"]) == ("x", "12.5")
    assert (await srv.render_plate(section_axis="z"))["error"] == "bad_param"
    _env(monkeypatch, caps=())
    out = await srv.render_plate(view="preview", belt="raw")
    assert "render_belt" in out["error"] and r.call_count == 2


@respx.mock
async def test_refusals_keep_what_the_agent_needs_to_correct_the_call(monkeypatch):
    _env(monkeypatch)
    respx.put(f"{U}/plates/0").mock(return_value=httpx.Response(
        400, json={"error": "bad_bed_type", "allowed": ["Cool Plate", "Textured PEI Plate"]}))
    out = await srv.set_plate_settings(0, bed_type="Glass")
    assert out["allowed"] == ["Cool Plate", "Textured PEI Plate"] and "errors" not in out
