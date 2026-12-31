import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from mcp.server.mcpserver.exceptions import ToolError

import orcaslicer_mcp.server as srv
from orcaslicer_mcp import client, toolsets

BASE = "http://x:13130"
ALL = set(srv.mcp._tool_manager._tools)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ORCA_API_URL", BASE)
    monkeypatch.setenv("ORCA_API_TOKEN", "t")
    monkeypatch.delenv(toolsets.TOOLS_ENV, raising=False)
    monkeypatch.delenv(toolsets.READ_ONLY_ENV, raising=False)
    monkeypatch.setattr(client, "_BACKENDS", {})
    monkeypatch.setattr(srv, "_listed_for_plugin", None)


def _orca(backend):
    body = {"backend": "plugin"} if backend == "plugin" else {"capabilities": ["status"]}
    return respx.get(f"{BASE}/api/v1/status").mock(return_value=httpx.Response(200, json=body))


async def _names():
    return {t.name for t in await srv.mcp.list_tools()}


def _context():
    return SimpleNamespace(session=SimpleNamespace(send_tool_list_changed=AsyncMock()),
                           notify_tools_changed=AsyncMock())


def test_the_sets_name_real_tools():
    assert toolsets.PLUGIN_TOOLS <= ALL and toolsets.CORE_TOOLS <= ALL


def test_core_holds_every_tool_the_prompts_name():
    text = srv.prompt_slice_a_model("m.stl") + srv.prompt_optimize_print_time() + srv.prompt_edit_preset_safely("x")
    named = set(re.findall(r"\w+", text)) & ALL - {"slice"}  # "slice" is also just a word
    assert named - {"edit_preset"} <= toolsets.CORE_TOOLS  # named only to say: don't use it


@respx.mock
async def test_the_build_offers_everything():
    _orca("build")
    assert await _names() == ALL


@respx.mock
async def test_the_plugin_offers_what_it_serves():
    _orca("plugin")
    assert await _names() == toolsets.PLUGIN_TOOLS


@respx.mock
async def test_all_offers_everything_on_the_plugin_too(monkeypatch):
    monkeypatch.setenv(toolsets.TOOLS_ENV, "all")
    _orca("plugin")
    assert await _names() == ALL


@respx.mock
async def test_everything_is_offered_while_orcaslicer_is_closed():
    respx.get(f"{BASE}/api/v1/status").mock(side_effect=httpx.ConnectError("refused"))
    assert await _names() == ALL


@respx.mock
async def test_core(monkeypatch):
    monkeypatch.setenv(toolsets.TOOLS_ENV, "core")
    _orca("build")
    assert await _names() == toolsets.CORE_TOOLS


@respx.mock
async def test_a_tool_that_is_not_listed_still_runs(monkeypatch):
    monkeypatch.setenv(toolsets.TOOLS_ENV, "core")
    _orca("build")
    respx.get(f"{BASE}/api/v1/plates").mock(return_value=httpx.Response(200, json={"plates": []}))
    assert "list_plates" not in await _names()
    assert "plates" in str(await srv.mcp.call_tool("list_plates", {}))


@respx.mock
async def test_read_only_neither_lists_nor_runs_a_change(monkeypatch):
    monkeypatch.setenv(toolsets.READ_ONLY_ENV, "1")
    monkeypatch.setenv(toolsets.TOOLS_ENV, "all")
    _orca("build")
    config = respx.route(method="PUT")
    names = await _names()
    assert {"get_status", "get_config", "render_plate"} <= names
    for name in ALL - names:
        with pytest.raises(ToolError, match="read_only"):
            await srv.mcp.call_tool(name, {})
    # These say read-only to the assistant because they restore, but they change settings on the way.
    assert not {"compare_orientations", "compare_slices", "compare_settings", "set_config", "slice", "save_gcode", "remember"} & names
    assert not config.called


@pytest.mark.parametrize("value, on", [("", False), ("0", False), ("false", False), ("Off", False), ("1", True),
                                       ("true", True), ("ture", True), ("${user_config.read_only}", False)])
def test_read_only_values(monkeypatch, value, on):
    monkeypatch.setenv(toolsets.READ_ONLY_ENV, value)
    assert toolsets.read_only() is on


def test_an_unknown_tool_list_is_auto_and_said_so(monkeypatch):
    monkeypatch.setenv(toolsets.TOOLS_ENV, "cores")
    assert toolsets.tool_mode() == "auto" and "cores" in toolsets.warnings()[0]
    monkeypatch.setenv(toolsets.TOOLS_ENV, "Core")
    assert toolsets.tool_mode() == "core" and toolsets.warnings() == []


@respx.mock
async def test_the_client_is_told_when_another_orcaslicer_answers():
    respx.get(f"{BASE}/api/v1/status").mock(side_effect=httpx.ConnectError("refused"))
    assert await _names() == ALL
    ctx = _context()
    await srv.mcp.call_tool("get_status", {}, ctx)
    ctx.session.send_tool_list_changed.assert_not_awaited()  # nothing new is known
    _orca("plugin")
    await srv.mcp.call_tool("get_status", {}, ctx)
    await srv.mcp.call_tool("get_status", {}, ctx)
    ctx.session.send_tool_list_changed.assert_awaited_once()
    ctx.notify_tools_changed.assert_awaited_once()
    assert await _names() == toolsets.PLUGIN_TOOLS


def test_the_extension_passes_both_settings():
    from pathlib import Path
    manifest = json.loads((Path(__file__).parent.parent / "packaging/mcpb/manifest.json").read_text(encoding="utf-8"))
    env = manifest["server"]["mcp_config"]["env"]
    for name, field in ((toolsets.TOOLS_ENV, "tools"), (toolsets.READ_ONLY_ENV, "read_only")):
        assert env[name] == "${user_config.%s}" % field and field in manifest["user_config"]
