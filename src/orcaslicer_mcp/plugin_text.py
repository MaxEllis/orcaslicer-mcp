"""What the assistant says when the OrcaSlicer MCP plugin (stock OrcaSlicer) cannot do something.

A tester on the plugin asked for a slice and got one paragraph that named no action and offered
only "install the build", the thing she came to avoid (usability test 2026-11-09, M9). Each
refusal now names what failed, gives the way to do it by hand in OrcaSlicer first, and mentions
the OrcaSlicer MCP build second.
"""
from __future__ import annotations

BUILD_URL = "https://github.com/MaxEllis/OrcaSlicer/releases"

_SLICE = ("ask the user to press Slice plate (top right of the OrcaSlicer window), then read the "
          "result with get_slice_status (OrcaSlicer MCP plugin 0.2.0 or later; with an older plugin, "
          "ask the user for the print time and filament use it shows)")
_GCODE = ("ask the user to slice in OrcaSlicer and use Export G-code (or Print) themselves")
_OBJECTS = "ask the user to do it on the plate in the OrcaSlicer window"
_PLATES = "ask the user to use the plate buttons in the OrcaSlicer window"
_PROJECTS = ("ask the user to use OrcaSlicer's File menu (New Project, Open Project, "
             "Save Project)")
_PER_OBJECT = ("ask the user to right-click the object in OrcaSlicer and change it there")

# tool name -> (what failed, the way by hand)
_ACTIONS: dict[str, tuple[str, str]] = {
    "slice": ("Slicing", _SLICE),
    "slice_and_wait": ("Slicing", _SLICE),
    "apply_and_slice": ("Slicing", _SLICE),
    "compare_slices": ("Comparing slices", "change one setting at a time and " + _SLICE),
    "compare_orientations": ("Trying a part several ways up", "ask the user to press Auto orient in OrcaSlicer's "
                             "toolbar above the plate, then " + _SLICE),
    "compare_settings": ("Comparing slices", "change one setting at a time and " + _SLICE),
    "get_slice_status": ("Reading slice results", _SLICE),
    "get_slice_warnings": ("Reading slice warnings",
                           "ask the user to slice in OrcaSlicer and read you any warnings it shows"),
    "get_slice_breakdown": ("Reading the slice breakdown",
                            "ask the user to slice and read the per-feature times from OrcaSlicer's "
                            "preview legend"),
    "cancel_slice": ("Stopping a slice", "ask the user to stop it in the OrcaSlicer window"),
    "get_gcode": ("Reading the G-code", _GCODE),
    "save_gcode": ("Saving the G-code", _GCODE),
    "describe_plate": ("Describing the sliced plate",
                       "ask the user to slice in OrcaSlicer and describe the preview, or share a "
                       "screenshot"),
    "render_plate": ("Rendering a picture of the plate",
                     "ask the user to look at the plate in the OrcaSlicer window and describe it, "
                     "or share a screenshot"),
    "arrange_plate": ("Arranging the plate",
                      "ask the user to press Arrange all objects in OrcaSlicer's toolbar above the plate"),
    "auto_orient": ("Auto-orienting objects",
                    "ask the user to press Auto orient in OrcaSlicer's toolbar above the plate"),
    "get_job_status": ("Checking OrcaSlicer's background jobs",
                       "ask the user whether OrcaSlicer still shows a progress bar"),
    "load_model": ("Loading a model",
                   "ask the user to drag the file onto the plate in OrcaSlicer, or use File > Import"),
    "transform_object": ("Moving, rotating or scaling an object", _OBJECTS),
    "duplicate_object": ("Copying an object", _OBJECTS),
    "delete_object": ("Removing an object", _OBJECTS),
    "check_placement": ("Checking placement", _OBJECTS),
    "set_object_config": ("Per-object settings", _PER_OBJECT),
    "set_layer_height": ("Variable layer height", _PER_OBJECT),
    "set_height_range": ("Height-range settings", _PER_OBJECT),
    "list_plates": ("Listing plates", _PLATES),
    "add_plate": ("Adding a plate", _PLATES),
    "select_plate": ("Switching plates", _PLATES),
    "delete_plate": ("Deleting a plate", _PLATES),
    "move_object_to_plate": ("Moving an object to another plate", _PLATES),
    "save_project": ("Saving the project", _PROJECTS),
    "open_project": ("Opening a project", _PROJECTS),
    "open_recent_project": ("Opening a recent project", "ask the user to use File > Recent Projects in OrcaSlicer"),
    "new_project": ("Starting a new project", _PROJECTS),
    "list_recent_projects": ("Listing recent projects", "ask the user to look at File > Recent Projects in OrcaSlicer"),
    "forget_recent_project": ("Editing the recent projects list", "ask the user to do it in OrcaSlicer's File > Recent Projects"),
    "browse_projects": ("Listing project files", "ask the user to look in the folder themselves"),
    "move_project_file": ("Moving a project file", "ask the user to move or rename the file themselves"),
    "delete_project_file": ("Deleting a project file", "ask the user to delete the file themselves"),
    "save_preset": ("Saving a preset",
                    "ask the user to click the save icon beside the preset name in OrcaSlicer's "
                    "settings sidebar"),
    "edit_preset": ("Saving a preset",
                    "change the settings with set_config, then ask the user to click the save icon "
                    "beside the preset name in OrcaSlicer's settings sidebar"),
    "rename_preset": ("Renaming a preset",
                      "ask the user to save it under the new name in OrcaSlicer (the save icon beside "
                      "the preset name) and delete the old one"),
    "delete_preset": ("Deleting a preset",
                      "ask the user to select it in OrcaSlicer and use the delete icon beside its name"),
    "watch_events": ("Watching OrcaSlicer's events", "ask the user what changed in the window"),
    "get_filament_slots": ("Listing the filament slots one by one",
                           "get_status lists each slot's preset under presets.filament; for colours and types "
                           "ask the user to look at the filament list in OrcaSlicer's sidebar"),
    "set_filament_slot_preset": ("Switching one filament slot's preset",
                                 "ask the user to pick the preset in that slot's list in OrcaSlicer's sidebar"),
    "set_config:filament_slot": ("Writing one filament slot's preset",
                                 "ask the user to click the edit button beside that slot in OrcaSlicer's sidebar "
                                 "first; set_config without filament_slot then writes that slot's preset, the one "
                                 "open in the Filament settings"),
    "cut_object": ("Cutting an object", "ask the user to select the object and use the Cut tool (C) in OrcaSlicer"),
    "add_modifier": ("Adding a modifier",
                     "ask the user to right-click the object in OrcaSlicer's object list and use Add modifier"),
    "remove_modifier": ("Removing a modifier",
                        "ask the user to right-click the modifier in OrcaSlicer's object list and delete it"),
    "object_tool": ("Running an object tool",
                    "ask the user to right-click the object and use Lay on face (F), Drop to bed, Fix model, "
                    "Reload from disk or Fill bed with copies"),
    "mesh_boolean": ("Combining objects with a mesh boolean",
                     "ask the user to select the object and use the Mesh boolean tool in OrcaSlicer"),
    "add_part": ("Adding a part or negative volume",
                 "ask the user to right-click the object in OrcaSlicer's object list and use Add part or "
                 "Add negative volume"),
    "remove_part": ("Removing a part", "ask the user to right-click the part in OrcaSlicer's object list and delete it"),
    "assign_filament": ("Setting an object's filament",
                        "ask the user to click the filament number beside the object or part in OrcaSlicer's object list"),
    "add_primitive": ("Adding a primitive", "ask the user to right-click the empty plate and use Add primitive"),
    "align_objects": ("Aligning objects", "ask the user to select the objects and use the Align tool in OrcaSlicer"),
    "set_plate_settings": ("Changing a plate's settings",
                           "ask the user to click the settings icon on that plate in OrcaSlicer's 3D view"),
    "order_objects": ("Ordering the objects", "ask the user to use Order By in OrcaSlicer's object list"),
    "add_filament": ("Adding a filament slot", "ask the user to click the + beside the filament list in the sidebar"),
    "add_mixed_filament": ("Adding a mixed filament",
                           "ask the user to add a mixed filament from the filament list in OrcaSlicer's sidebar"),
    "remove_filament": ("Removing a filament slot",
                        "ask the user to click the - beside the filament list in OrcaSlicer's sidebar"),
    "paint_object": ("Painting an object",
                     "ask the user to select the object and use the matching painting tool in OrcaSlicer"),
    "texture_object": ("Texturing an object",
                       "ask the user to select the object and use the Texture displacement tool, then Bake"),
    "publish_project": ("Publishing a 3MF", "ask the user to use File > Publish 3MF in OrcaSlicer"),
    "render_plate:views": ("Rendering an X-ray, section or raw belt view",
                           "render_plate without xray, section_axis and belt gives the normal views"),
    "rename_plate": ("Naming a plate", "ask the user to double-click the plate's name in the OrcaSlicer window"),
    "get_layer_gcode": ("Reading the pauses and filament changes",
                        "ask the user to look at the marks on the layer slider in OrcaSlicer's preview"),
    "set_layer_gcode": ("Adding a pause or filament change",
                        "ask the user to right-click the + on the layer slider in OrcaSlicer's preview at that height"),
    "run_calibration": ("Setting up a calibration test", "ask the user to pick the test from OrcaSlicer's Calibration menu"),
    "list_plugins": ("Listing OrcaSlicer's other plugins",
                     "ask the user to open OrcaSlicer's main menu (the icon beside File) > Plugins and read you the list"),
    "set_plugin_config": ("Changing a plugin's options",
                          "ask the user to open OrcaSlicer's Plugins window and use Configure on that plugin"),
    "run_plugin": ("Running a plugin", "ask the user to open OrcaSlicer's Plugins window and press Run on that plugin"),
    "render_plate:camera": ("Rendering from a free camera angle",
                            "render_plate without yaw, pitch and zoom gives the fixed views"),
    "list_printers": ("Listing the Device tab's printers",
                      "ask the user which printer is selected in OrcaSlicer's Device tab"),
    "select_printer": ("Switching the printer in the Device tab",
                       "ask the user to click the printer in OrcaSlicer's Device tab"),
    "save_preset:filament_slot": ("Saving one filament slot's preset",
                                  "ask the user to click the edit button beside that slot in OrcaSlicer's sidebar, "
                                  "then the save icon beside the preset name"),
}


def plugin_refusal(tool: str | None) -> dict:
    """The reply for a tool the plugin cannot serve."""
    action, by_hand = _ACTIONS.get(tool or "", ("That", "ask the user to do it in the OrcaSlicer window"))
    text = (f"not_available_in_plugin: {action} isn't available through the OrcaSlicer MCP plugin "
            f"(stock OrcaSlicer). By hand: {by_hand}. For the assistant to do this itself, the user "
            f"would need the OrcaSlicer MCP build instead: {BUILD_URL}")
    return {"error": text, "action": tool, "by_hand": by_hand[0].upper() + by_hand[1:] + "."}


def plugin_note(tool: str | None) -> tuple[str, str, str]:
    """The refused row for OrcaSlicer's MCP panel: (text, value, detail)."""
    action, by_hand = _ACTIONS.get(tool or "", ("That", "ask the user to do it in the OrcaSlicer window"))
    hand = by_hand[0].upper() + by_hand[1:]
    return (action, "Not in the plugin",
            f"The OrcaSlicer MCP plugin can't do this. By hand: {hand}. The OrcaSlicer MCP build can do it for the assistant.")
