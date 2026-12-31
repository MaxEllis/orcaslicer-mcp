"""Every orcaslicer-mcp tool, called through the MCP server against the plugin (fake host).

Each tool must land in one of three buckets: it works, it says plainly that it needs the
OrcaSlicer MCP build, or it does not use OrcaSlicer at all (printer / knowledge tools). A tool that
answers with the generic "not available on this OrcaSlicer build (needs M4a)" means orcaslicer-mcp
has a path that does not know about the plugin. Run with ORCASLICER_MCP_SRC pointing at a checkout
that has the plugin-aware errors (orcaslicer-mcp branch plugin-update); skipped otherwise.
"""
import asyncio
import json
import os
import pathlib
import sys

import pytest

import fake_orca

S = fake_orca.STATE

try:
    from orcaslicer_mcp import errors as _errors
    HAS_PLUGIN_ERRORS = hasattr(_errors, "PLUGIN_LIMITS")
except ImportError:
    HAS_PLUGIN_ERRORS = False

pytestmark = pytest.mark.skipif(not HAS_PLUGIN_ERRORS, reason="orcaslicer-mcp without plugin-aware errors")

# Arguments for tools whose required parameters need a real-looking value.
ARGS = {
    "set_config": {"changes": {"layer_height": 0.24}},
    "select_preset": {"type": "print", "name": "My Fast"},
    "set_filament_slot_preset": {"slot": 1, "name": "Generic PLA"},
    "get_preset_config": {"type": "printer", "name": "Fake Printer 0.4"},
    "describe_setting": {"key": "layer_height"},
    "search_settings": {"query": "layer height"},
    "wait_for_printer": {"until": "heated"},
    "edit_preset": {"type": "print", "name": "My Fast", "changes": {"wall_loops": 3}},
    "rename_preset": {"type": "print", "old_name": "My Fast", "new_name": "My Faster"},
    "compare_slices": {"variants": [{"name": "a", "changes": {}}, {"name": "b", "changes": {"layer_height": 0.3}}]},
    "compare_orientations": {"object_id": 0},
    "forget_recent_project": {"all": True},
    "compare_settings": {"key": "layer_height", "values": [0.2, 0.3]},
    "add_modifier": {"object_id": 0, "shape": "box", "size_mm": [10, 10, 10], "settings": {"wall_loops": 4}},
    "run_calibration": {"test": "temperature_tower", "start": 230, "end": 190, "step": 5},
    "object_tool": {"object_id": 0, "action": "drop"},
    "mesh_boolean": {"object_id": 0, "tool_id": 1, "op": "union"},
    "add_part": {"object_id": 0, "shape": "box", "size_mm": [10, 10, 10]},
    "assign_filament": {"object_id": 0, "filament": 1},
    "add_primitive": {"shape": "box", "size_mm": [10, 10, 10]},
    "align_objects": {"object_ids": [0, 1], "how": "x_min"},
    "set_plate_settings": {"plate": 0, "print_sequence": "by object"},
    "order_objects": {"plate": 0, "by": "name"},
    "add_mixed_filament": {"components": [1, 2]},
    "remove_filament": {"filament": 2},
    "paint_object": {"object_id": 0, "what": "support"},
}
# Tools that talk to the printer, not OrcaSlicer (the fake printer address is unreachable).
PRINTER_TOOLS = {"check_printer_match", "get_printer_status", "list_print_history", "wait_for_printer"}
EXPECT_WORKS = {"get_status", "get_config", "set_config", "list_presets", "get_preset_config",
                "select_preset", "list_objects", "get_project",
                # after the user pressed Slice plate (plugin 0.2.0)
                "get_slice_status", "get_slice_warnings", "get_gcode", "describe_plate", "save_gcode"}
# A preset switch is refused while any edit is unsaved (OrcaSlicer would ask in a window).
SWITCHES_PRESETS = {"select_preset", "rename_preset", "set_filament_slot_preset"}
READS_THE_SLICE = {"get_slice_status", "get_slice_warnings", "get_slice_breakdown", "get_gcode",
                   "describe_plate", "save_gcode"}
CUBE = pathlib.Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "cube_flat.gcode.xz"


def _fill(schema: dict) -> dict:
    out = {}
    props = schema.get("properties", {})
    for name in schema.get("required", []):
        t = props.get(name, {}).get("type")
        out[name] = {"string": "x", "integer": 0, "number": 0.2, "boolean": False, "object": {},
                     "array": []}.get(t, "x")
    return out


def _text(result) -> str:
    content = getattr(result, "content", None)
    if content is None:  # older SDKs return (content, structured) or a list
        content = result[0] if isinstance(result, tuple) else result
    return " ".join(getattr(c, "text", None) or json.dumps(c, default=str) for c in content)


def test_every_tool_is_honest_about_the_plugin(folder, plugin, monkeypatch, capsys, tmp_path):
    import lzma
    from conftest import gcode_file, slice_now
    gcode = gcode_file(folder, lzma.open(CUBE, "rt").read())
    monkeypatch.setenv("PRINT_OUTCOMES_DIR", str(tmp_path / "outcomes"))
    monkeypatch.setenv("ORCA_API_URL", plugin.base)
    monkeypatch.setenv("ORCA_API_TOKEN", plugin._token)
    monkeypatch.setenv("ORCA_API_TIMEOUT", "15")
    for k in ("ORCA_PRINTER_URL", "ORCA_PRINTER_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    from orcaslicer_mcp import server

    async def go():
        rows = {}
        for tool in await server._all_tools():
            args = ARGS.get(tool.name) or _fill(tool.input_schema)
            if tool.name in READS_THE_SLICE:  # earlier tools change settings: the user slices again first
                slice_now(plugin, gcode)
            if tool.name in SWITCHES_PRESETS:  # earlier tools leave unsaved edits: the user saves or discards them
                for coll in (S.bundle.prints, S.bundle.filaments, S.bundle.printers):
                    for p in coll.presets:
                        p._cfg = dict(p._saved)
            try:
                text = _text(await server.mcp.call_tool(tool.name, args))
            except Exception as e:  # validation of made-up args, etc.
                text = f"EXCEPTION {type(e).__name__}: {e}"
            rows[tool.name] = text
        return rows

    rows = asyncio.run(go())
    buckets = {"works": [], "needs_build": [], "printer": [], "other": []}
    for name, text in sorted(rows.items()):
        if name in PRINTER_TOOLS:
            buckets["printer"].append(name)
        elif '"error"' in text and "OrcaSlicer MCP plugin" in text:
            buckets["needs_build"].append(name)
        elif '"error"' in text or "EXCEPTION" in text:
            buckets["other"].append(name)
        else:
            buckets["works"].append(name)
        assert "needs M4" not in text and "not available on this OrcaSlicer build" not in text, (name, text)
    with capsys.disabled():
        for b, names in buckets.items():
            print(f"\n{b} ({len(names)}): {', '.join(names)}")
        for name in buckets["other"]:
            print(f"  {name}: {rows[name][:220]!r}")
    assert EXPECT_WORKS <= set(buckets["works"]), EXPECT_WORKS - set(buckets["works"])
    assert buckets["other"] == [], buckets["other"]
    # The tools offered while the plugin is connected are exactly the ones it serves.
    from orcaslicer_mcp.toolsets import PLUGIN_TOOLS
    assert set(buckets["works"]) | PRINTER_TOOLS == PLUGIN_TOOLS
