"""The slicing bench's scoring, without OrcaSlicer. `bench.py --agent solution` checks the cases against a real one."""
import importlib.util
import struct
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("bench", Path(__file__).parents[1] / "bench" / "bench.py")
bench = importlib.util.module_from_spec(_spec)
sys.modules["bench"] = bench
_spec.loader.exec_module(bench)

BRACKET = {"time_s": 1000, "filament_g": 8.0, "support_g": 0, "height_mm": 30.0, "bed_mm2": 304, "patches": [304],
           "mid_air_starts": [], "warnings": [], "wall_loops": 3.0, "sparse_infill_density": 15.0,
           "top_shell_layers": 4.0, "bottom_shell_layers": 3.0, "nozzle_temperature": 220.0, "layer_height": 0.2}


@pytest.mark.parametrize("change,passes", [({"time_s": 800, "layer_height": 0.28}, True), ({}, False),
                                           ({"time_s": 700, "wall_loops": 2.0}, False),
                                           ({"time_s": 700, "height_mm": 40.0}, False)])
def test_faster_must_not_cost_strength(change, passes):
    case = next(c for c in bench.CASES if c.name == "faster")
    case.start = BRACKET
    assert all(bench.score(case, BRACKET | change).values()) is passes


def test_a_plate_that_does_not_slice_fails_every_check():
    for case in bench.CASES:
        assert not any(bench.score(case, {"error": "slice_not_started"}).values())


def test_parts_are_written_as_whole_stl_files(tmp_path):
    for case in bench.CASES:
        for name, boxes in case.parts.items():
            bench.write_stl(tmp_path / name, boxes)
            data = (tmp_path / name).read_bytes()
            assert struct.unpack("<I", data[80:84])[0] == 12 * len(boxes) and len(data) == 84 + 50 * 12 * len(boxes)
