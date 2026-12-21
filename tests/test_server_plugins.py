"""list_plugins, set_plugin_config and run_plugin: the plugins installed in OrcaSlicer, used without knowing them in advance."""
import json

import httpx
import pytest
import respx

import orcaslicer_mcp.server as srv

BASE = "http://x:13130"
PLUGINS = [{"key": "k1", "name": "Brim ears", "active": True,
            "capabilities": [{"type": "script", "name": "Add ears", "enabled": True, "runnable": True,
                              "config": {"ear_diameter": 8}}]}]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ORCA_API_TOKEN", "tok")
    monkeypatch.setenv("ORCA_API_URL", BASE)
    monkeypatch.setattr(srv.asyncio, "sleep", _no_sleep)


async def _no_sleep(_s):
    return None


def _status(caps=("status", "plugins"), backend=None):
    body = {"capabilities": list(caps)}
    if backend:
        body["backend"] = backend
    respx.get(f"{BASE}/api/v1/status").mock(return_value=httpx.Response(200, json=body))


@respx.mock
async def test_list_plugins():
    _status()
    respx.get(f"{BASE}/api/v1/plugins").mock(return_value=httpx.Response(200, json={"plugins": PLUGINS, "run": None}))
    out = await srv.list_plugins()
    assert out["plugins"][0]["capabilities"][0]["config"] == {"ear_diameter": 8}


@respx.mock
async def test_older_build_says_what_is_missing():
    _status(caps=("status",))
    out = await srv.list_plugins()
    assert "capability 'plugins'" in out["error"]


@respx.mock
async def test_stock_orcaslicer_plugin_gives_the_way_by_hand():
    _status(caps=("status",), backend="plugin")
    out = await srv.run_plugin("k1", "Add ears")
    assert out["error"].startswith("not_available_in_plugin: Running a plugin")
    assert "Run" in out["by_hand"]


@respx.mock
async def test_set_plugin_config_sends_type_only_when_given():
    _status()
    route = respx.put(f"{BASE}/api/v1/plugins/config").mock(return_value=httpx.Response(
        200, json={"ok": True, "before": {"ear_diameter": 8}, "config": {"ear_diameter": 10}}))
    out = await srv.set_plugin_config("k1", "Add ears", {"ear_diameter": 10})
    assert out["before"] == {"ear_diameter": 8}
    assert json.loads(route.calls.last.request.content) == {
        "plugin": "k1", "capability": "Add ears", "config": {"ear_diameter": 10}}
    await srv.set_plugin_config("k1", "Add ears", {}, type="script")
    assert json.loads(route.calls.last.request.content)["type"] == "script"


@respx.mock
async def test_run_plugin_waits_for_the_result():
    _status()
    run = respx.post(f"{BASE}/api/v1/plugins/run").mock(return_value=httpx.Response(202, json={"started": True}))
    running = {"run": {"running": True, "plugin": "k1", "capability": "Add ears", "result": None}}
    done = {"run": {"running": False, "plugin": "k1", "capability": "Add ears",
                    "result": {"status": "success", "message": "Added 12 ears", "data": ""}}}
    respx.get(f"{BASE}/api/v1/plugins/run").mock(side_effect=[httpx.Response(200, json=running),
                                                              httpx.Response(200, json=done)])
    out = await srv.run_plugin("k1", "Add ears")
    assert json.loads(run.calls.last.request.content) == {"plugin": "k1", "capability": "Add ears"}
    assert out["result"]["message"] == "Added 12 ears"


@respx.mock
async def test_run_plugin_passes_on_a_refusal():
    _status()
    respx.post(f"{BASE}/api/v1/plugins/run").mock(return_value=httpx.Response(
        422, json={"error": "plugin_not_active", "detail": "tick Activate for it in OrcaSlicer's Plugins window"}))
    out = await srv.run_plugin("k1", "Add ears")
    assert "plugin_not_active" in out["error"]


@respx.mock
async def test_running_a_slicing_pipeline_capability_says_how_it_is_used():
    _status()
    respx.post(f"{BASE}/api/v1/plugins/run").mock(return_value=httpx.Response(
        404, json={"error": "unknown_capability", "detail": "not a Script capability of this plugin"}))
    caps = [{"type": "slicing-pipeline", "name": "Support Fins", "enabled": True, "runnable": False, "config": {}},
            {"type": "script", "name": "Support Fins - Check setup", "enabled": True, "runnable": True, "config": {}}]
    respx.get(f"{BASE}/api/v1/plugins").mock(return_value=httpx.Response(
        200, json={"plugins": [{"key": "fins", "name": "Support Fins", "active": True, "capabilities": caps}], "run": None}))
    out = await srv.run_plugin("fins", "Support Fins")
    assert out["error"] == "not_a_script"
    assert "during each slice" in out["detail"]
    assert out["scripts"] == ["Support Fins - Check setup"]
    out = await srv.run_plugin("fins", "Nope")
    assert out["error"] == "unknown_capability" and out["scripts"] == ["Support Fins - Check setup"]
