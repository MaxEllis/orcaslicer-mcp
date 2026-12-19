"""retraction_load: retractions per filament, counted from the G-code the way the printer runs it."""
from orcaslicer_mcp.retraction_load import analyse


def _islands(n, extrude, retract, tool="T0"):
    """n tiny islands in relative E: print `extrude` mm, retract, travel, unretract."""
    lines = ["M83", tool]
    for _ in range(n):
        lines += [f"G1 X1 Y1 E{extrude}", f"G1 E-{retract} F2400", "G1 X20 Y20 F12000", f"G1 E{retract} F2400"]
    return "\n".join(lines)


def test_tiny_islands_are_short_retractions_and_warn():
    out = analyse(_islands(100, extrude=0.3, retract=0.8))
    f = out["filaments"][0]
    assert f["filament"] == 1 and f["retractions"] == 100
    assert f["retracted_mm"] == 80.0 and f["extruded_mm"] == 30.0
    assert f["short_retractions"] == 99 and f["short_share"] == 0.99
    assert len(out["warnings"]) == 1 and "Filament 1" in out["warnings"][0]


def test_long_runs_between_retractions_do_not_warn():
    out = analyse(_islands(100, extrude=20, retract=0.8))
    f = out["filaments"][0]
    assert f["short_retractions"] == 0 and f["retracted_per_extruded"] == 0.04
    assert out["warnings"] == []


def test_unretract_is_not_counted_as_printed_and_absolute_e_with_g92_works():
    text = "\n".join(["M82", "G92 E0", "G1 X1 E5", "G1 E4.2", "G1 X9", "G1 E5", "G1 X2 E7", "G92 E0", "G1 X3 E1"])
    f = analyse(text)["filaments"][0]
    assert f["retractions"] == 1 and f["retracted_mm"] == 0.8
    assert f["extruded_mm"] == 8.0  # 5 + 2 + 1, the 0.8 refill left out


def test_wipe_moves_with_xy_count_as_one_retraction_and_tools_are_separate():
    text = "\n".join(["M83", "T1", "G1 X1 E3", "G1 X2 Y2 E-0.3", "G1 X3 Y3 E-0.5", "G1 E0.8", "G1 X4 E3",
                      "T0", "G1 X5 E2", "G10", "G11", "G1 X6 E2"])
    rows = {r["filament"]: r for r in analyse(text)["filaments"]}
    assert rows[2]["retractions"] == 1 and rows[2]["retracted_mm"] == 0.8 and rows[2]["extruded_mm"] == 6.0
    assert rows[1]["retractions"] == 1 and rows[1]["retracted_mm"] == 0.0  # firmware retraction: no length


def test_few_retractions_never_warn():
    assert analyse(_islands(10, extrude=0.1, retract=2))["warnings"] == []
