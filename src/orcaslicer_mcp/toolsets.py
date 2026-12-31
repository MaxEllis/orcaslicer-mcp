"""Which tools the assistant is offered, and which it may run.

ORCA_MCP_TOOLS picks the list:
- auto (default): every tool the connected OrcaSlicer can serve. The OrcaSlicer MCP plugin serves PLUGIN_TOOLS only,
  so the rest are left out while it is connected; with the build, or before OrcaSlicer has answered, all are listed.
- core: the CORE_TOOLS among those, for apps that send every tool's description to the model.
- all: every tool, whatever is connected.
These choose what is listed. A tool that isn't listed still runs when it is called by name.

ORCA_MCP_READ_ONLY=1 is a lock, not a listing choice: tools that change anything are neither listed nor run.
"""
from __future__ import annotations

from .discovery import env_value

TOOLS_ENV = "ORCA_MCP_TOOLS"
READ_ONLY_ENV = "ORCA_MCP_READ_ONLY"

# What works on the plugin (stock OrcaSlicer). plugin/tests/test_tool_matrix.py calls every tool against the plugin
# and fails when this differs from what it finds.
PLUGIN_TOOLS = frozenset({
    "check_placement", "check_printer_match", "check_profile_physics", "consult", "describe_plate", "describe_setting",
    "diagnose_plate", "find_config_keys", "get_config", "get_gcode", "get_preset_config", "get_printer_status",
    "get_project", "get_slice_breakdown", "get_slice_status", "get_slice_warnings", "get_status", "list_objects",
    "list_presets", "list_print_history", "recall_prints", "remember", "save_gcode", "search_settings",
    "select_preset", "set_config", "wait_for_printer", "watch_events",
})

# Load, set, slice, judge: every tool the three prompts name, and what goes with them.
CORE_TOOLS = frozenset({
    "arrange_plate", "auto_orient", "check_placement", "check_profile_physics", "compare_orientations",
    "compare_slices", "consult", "describe_plate", "describe_setting", "get_config", "get_printer_status", "get_slice_breakdown",
    "get_slice_status", "get_slice_warnings", "get_status", "list_objects", "list_presets", "load_model",
    "recall_prints", "render_plate", "save_gcode", "save_preset", "search_settings", "select_preset", "set_config",
    "slice_and_wait", "transform_object",
})

# Marked read-only for the assistant because they put everything back, but they change settings and slice on the way.
_CHANGES_THEN_RESTORES = frozenset({"compare_orientations", "compare_settings", "compare_slices"})


def tool_mode() -> str:
    value = env_value(TOOLS_ENV).lower()
    return value if value in ("core", "all") else "auto"


def read_only() -> bool:
    """On for any value that doesn't plainly say off, so a typo locks rather than unlocks."""
    return env_value(READ_ONLY_ENV).lower() not in ("", "0", "false", "no", "off")


def warnings() -> list[str]:
    value = env_value(TOOLS_ENV)
    if value and value.lower() not in ("auto", "core", "all"):
        return [f"{TOOLS_ENV}: {value!r} is not auto, core or all, so auto is used"]
    return []


def runs_read_only(tool) -> bool:
    return bool(tool.annotations and tool.annotations.read_only_hint) and tool.name not in _CHANGES_THEN_RESTORES


def offered(tools: list, plugin: bool) -> list:
    """The tools to list, given whether the plugin is what answers."""
    mode = tool_mode()
    if mode == "core":
        tools = [t for t in tools if t.name in CORE_TOOLS]
    if plugin and mode != "all":
        tools = [t for t in tools if t.name in PLUGIN_TOOLS]
    if read_only():
        tools = [t for t in tools if runs_read_only(t)]
    return tools


def instructions() -> str:
    """What the assistant is told on top of the server instructions."""
    out = ""
    if tool_mode() == "core":
        out += "\nOnly the core tools are listed here, so some tools named above may be missing."
    if read_only():
        out += ("\nThis connector is read-only: tools that change OrcaSlicer, its files or saved notes are switched "
                "off. Tell the user what to change, and let them do it.")
    return out
