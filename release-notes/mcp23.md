> Stock OrcaSlicer 2.6.0 will have its own MCP server built in. Once 2.6.0 is out, switch to it and turn on the MCP server in Preferences > General > AI features. I'll archive this fork then.

This build moves to OrcaSlicer 2.5.4 and adds new Remote API routes. You can use them through orcaslicer-mcp 0.1.30.

## Added
- **Cut an object** at a height above the bed. Keep both parts or one, and turn the lower part over onto its cut face if you like.
- **Modifiers**: put a box, cylinder or sphere on an object with its own settings, such as denser infill around a screw hole, and take it off again.
- **Plate names.**
- **Pauses, filament changes and custom G-code at a height**, as the layer slider sets them. New custom G-code needs Preferences > Remote API > "Allow script, G-code and connection edits". OrcaSlicer leaves them out when it prints one object at a time.
- **Calibration tests** from the Calibration menu: temperature tower, flow rate, pressure advance (tower, line or pattern), max volumetric speed, retraction and VFA.
- **Render from any side**: plate renders take a yaw, a pitch and a zoom.

## Fixed
- When two objects' paths clash, the slice now says so. Before, only the window showed it.
- A fresh start no longer reports the printer preset as modified.

## Changed
- Based on OrcaSlicer 2.5.4 (was 2.5.0), with all its fixes.

## Checked
- Linux: 3,272 of 3,273 unit tests passed. The one failure needs a UTF-8 locale and passes with one.
- Linux and Windows 11: every new route worked on a 20 mm cube, and so did the MCP tools that drive them. The full MCP flow (load, slice, render, save, reopen) passed.
- Render stress test: 250 rounds on Linux and 200 on Windows, no crashes. Closing the app 10 times in a row on Windows was clean.
- macOS (Apple silicon): every new route, all 77 MCP tools, the MCP flow and 10 clean closes passed. 2,063 render rounds ran with no crashes.

The Mac download is for Apple silicon only. On an Intel Mac, stay on mcp.20. Linux ARM, Flatpak and Windows ARM also have no build this time. The Mac app is ad-hoc signed and not notarized, so the first launch needs System Settings → Privacy & Security → Open Anyway. Checksums are in SHA256SUMS.txt.
