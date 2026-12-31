"""Slice-time warning when this plate's geometry went wrong before (past_failures.py)."""
import httpx
import pytest
import respx

import orcaslicer_mcp.server as srv
from orcaslicer_mcp import outcomes, past_failures

B = "http://x:13130"
OBJS = [{"id": 1, "name": "chest.stl", "size_mm": [80, 60, 40]}]
H = outcomes.geometry_hash_for(OBJS)
THEN = {"fan_max_speed": "100", "default_acceleration": "3000", "printhost_apikey": "old", "layer_height": "0.2"}
NOW = {"fan_max_speed": "60", "default_acceleration": "3000", "printhost_apikey": "new", "layer_height": "0.2"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("PRINT_OUTCOMES_DIR", str(tmp_path))
    monkeypatch.setenv("ORCA_API_TOKEN", "tok")
    monkeypatch.setenv("ORCA_API_URL", B)
    outcomes.connect(create=True).close()
    return tmp_path


def _print(n, status="completed", verdict=None, reason=None, settings=THEN, geometry=H):
    name = f"p{n}.gcode"
    outcomes.record_slice(name, "chest", geometry, settings, sliced_at=n * 1000.0)
    outcomes.record_outcome({"job_id": str(n), "filename": name, "status": status, "start_time": n * 1000.0 + 1,
                             "end_time": 1_800_000_000.0 + n * 86400}, failure_reason=reason)
    if verdict:
        outcomes.set_verdict(verdict, name)


def test_nothing_to_say_without_a_store_a_match_or_a_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("PRINT_OUTCOMES_DIR", str(tmp_path / "none"))
    assert past_failures.find(OBJS) == ([], 0)
    monkeypatch.setenv("PRINT_OUTCOMES_DIR", str(tmp_path))
    _print(1, verdict="clean")
    _print(2)
    _print(3, status="cancelled", geometry="another-plate")
    outcomes.record_slice("unprinted.gcode", "chest", H, THEN)
    assert past_failures.find(OBJS) == ([], 2)
    assert past_failures.find([]) == ([], 0)


def test_a_verdict_decides_before_the_job_result(store):
    _print(1, verdict="warped at the corners")      # finished, but the user says it failed
    _print(2, status="cancelled", verdict="Good, stopped it early on purpose")
    _print(3, status="error", reason="Lost communication with MCU")
    failed, total = past_failures.find(OBJS)
    assert total == 3 and [r["gcode_filename"] for r in failed] == ["p3.gcode", "p1.gcode"]


def test_the_block_names_the_latest_failure_and_what_changed_since(store):
    _print(1, status="cancelled")
    _print(2, verdict="came off the bed")
    out = past_failures.describe(*past_failures.find(OBJS), NOW)
    assert out["count"] == 2 and out["of"] == 2 and len(out["prints"]) == 2
    first = out["prints"][0]
    assert first["verdict"] == "came off the bed" and first["file"] == "p2.gcode"
    # the changed fan speed is listed; the printer key that also changed never is
    assert first["settings_changed_since"] == {"fan_max_speed": {"then": "100", "now": "60"}}
    assert out["summary"].startswith("2 of 2 past prints of this plate went wrong. The latest was on ")
    assert "you marked it 'came off the bed'. 1 setting changed since: fan_max_speed." in out["summary"]


def test_the_summary_says_when_the_settings_are_the_same(store):
    _print(1, status="error", reason="Heater extruder not heating at expected rate")
    out = past_failures.describe(*past_failures.find(OBJS), {**THEN, "printhost_apikey": "new"})
    assert out["summary"].endswith("the printer stopped with 'Heater extruder not heating at expected rate'. "
                                   "The settings are the same now as they were then.")


def _slice_routes(config=NOW):
    respx.get(f"{B}/api/v1/slice/status").mock(return_value=httpx.Response(200, json={
        "state": "done", "valid": True, "stats": {"estimated_time_seconds": 3600, "filament_used_g": 12}}))
    respx.get(f"{B}/api/v1/status").mock(return_value=httpx.Response(200, json={"app_version": "2.5.0"}))
    respx.get(f"{B}/api/v1/objects").mock(return_value=httpx.Response(200, json={"objects": OBJS}))
    return respx.get(f"{B}/api/v1/config").mock(return_value=httpx.Response(200, json={"config": config}))


@respx.mock
async def test_get_slice_status_carries_the_warning(store):
    _print(1, verdict="came off the bed")
    _slice_routes()
    out = await srv.get_slice_status()
    assert out["past_failures"]["count"] == 1 and "came off the bed" in out["past_failures"]["summary"]


@respx.mock
async def test_a_plate_that_never_failed_gets_no_warning_and_no_config_read(store):
    _print(1)
    config = _slice_routes()
    out = await srv.get_slice_status()
    assert "past_failures" not in out and not config.called


async def test_remember_puts_a_verdict_on_the_last_finished_print(store):
    _print(1)
    _print(2)
    outcomes.record_slice("later-unprinted.gcode", "chest", H, THEN, sliced_at=9e9)
    out = await srv.remember("warped at the corners", "print")   # no printer to ask: the store as it is
    assert out == {"verdict": "warped at the corners", "print": {
        "file": "p2.gcode", "model_name": "chest", "result": "success", "printed": True}}
    out = await srv.remember("clean", "print: p1.gcode")
    assert out["print"]["file"] == "p1.gcode" and out["verdict"] == "clean"
    failed, total = past_failures.find(OBJS)
    assert [r["gcode_filename"] for r in failed] == ["p2.gcode"] and total == 2


async def test_a_verdict_on_a_saved_slice_counts_without_a_printer_report(store):
    # a printer whose history can't be read: the slice save_gcode recorded is all there is
    outcomes.record_slice("bambu.gcode", "chest", H, THEN, sliced_at=1_800_000_000.0)
    assert past_failures.find(OBJS) == ([], 0)
    out = await srv.remember("came off the bed", "print")
    assert out["print"] == {"file": "bambu.gcode", "model_name": "chest", "result": None, "printed": False}
    failed, total = past_failures.find(OBJS)
    assert total == 1 and "you marked it 'came off the bed'" in past_failures.describe(failed, total, NOW)["summary"]


async def test_remember_says_so_when_there_is_no_print_to_mark(store, tmp_path, monkeypatch):
    assert (await srv.remember("clean", "print"))["error"] == "no_recorded_print"
    _print(1)
    assert (await srv.remember("clean", "print:other.gcode"))["error"] == "no_recorded_print"
    monkeypatch.setenv("ORCA_MCP_NOTES_DIR", str(tmp_path / "notes"))
    assert "saved" in await srv.remember("prints well at 215", "machine:X2/PLA")   # notes are untouched
