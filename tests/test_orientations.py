"""compare_orientations: the geometry, the verdict, and that the plate always comes back as it was."""
import asyncio
import copy

import pytest

import orcaslicer_mcp.server as srv
from orcaslicer_mcp import orientations as o
from orcaslicer_mcp.errors import Validation
from orcaslicer_mcp.plate_describe import LayerAcc, ObjectAcc, parse_gcode


def _close(a, b):
    return all(abs(x - y) < 1e-6 for r, s in zip(a, b) for x, y in zip(r, s))


@pytest.mark.parametrize("deg", [[0, 0, 0], [90, 0, 0], [0, 90, 0], [0, -90, 30], [20, 90, 50], [170, -60, 200], [0, 0, 45]])
def test_euler_angles_give_the_same_rotation_back(deg):
    m = o.rotation_matrix(deg)
    assert _close(o.rotation_matrix(o.euler_deg(m)), m)


@pytest.mark.parametrize("name,side", [("upside down", [0, 0, 1]), ("front side down", [0, -1, 0]),
                                       ("back side down", [0, 1, 0]), ("left side down", [-1, 0, 0]),
                                       ("right side down", [1, 0, 0])])
def test_each_turn_puts_the_side_it_names_on_the_bed(name, side):
    m = o.rotation_matrix([*o.TURNS[name][0], 0])
    assert sum(m[2][i] * side[i] for i in range(3)) == pytest.approx(-1)


def _obj(size=(60, 40, 4), rotation=(0, 0, 0), sunk=0.0):
    x, y, z = size
    return {"id": 7, "name": "p", "instances": 1, "plate": 0, "bbox_min": [100 - x / 2, 100 - y / 2, -sunk],
            "bbox_max": [100 + x / 2, 100 + y / 2, z - sunk], "size_mm": list(size),
            "transform": {"offset": [100, 100, z / 2 - sunk], "rotation": list(rotation), "scale": [1, 1, 1]}}


def test_a_flat_part_stood_on_its_edge_is_lifted_clear_of_the_bed():
    assert o.lift_needed(_obj(), [90, 0, 0]) == pytest.approx(18)      # 40 mm tall about a centre 2 mm up
    assert o.lift_needed(_obj(), [0, 0, 90]) == 0                      # turned on the bed
    assert o.lift_needed(_obj((10, 10, 40)), [90, 0, 0]) == 0          # lying down only goes lower
    assert o.lift_needed(_obj(), None, [3, 3, 3]) == pytest.approx(4)  # scaled about its centre
    assert o.lift_needed(_obj(sunk=1), [90, 0, 0]) == 0                # sunk into the bed on purpose


def _part(layers):
    """{layer: (part cells, support cells)}; each a set of x, one cell deep times 3."""
    def cells(xs):
        return {(x, y) for x in xs for y in range(3)}
    return ObjectAcc("p", {i: LayerAcc(cells=cells(c), support_cells=cells(s)) for i, (c, s) in layers.items()})


Z = [(0.2 * (i + 1), 0.2) for i in range(6)]


def test_a_patch_over_nothing_starts_in_mid_air_and_support_or_the_part_holds_it():
    pillar, arm = range(0, 4), range(10, 14)
    assert o.mid_air_starts(_part({0: (pillar, []), 1: ([*pillar, *arm], [])}), Z) == [0.4]
    assert o.mid_air_starts(_part({0: (pillar, arm), 1: (pillar, []), 2: ([*pillar, *arm], [])}), Z) == []
    assert o.mid_air_starts(_part({0: (pillar, []), 1: (range(0, 14), [])}), Z) == []  # reaches out from the pillar


@pytest.mark.parametrize("name", ["cube_flat", "bracket_corner_x3_support"])
def test_real_slices_that_print_have_no_mid_air_starts(gcode_fixture, name):
    plate = parse_gcode(gcode_fixture(name))
    for part in plate.objects.values():
        assert o.mid_air_starts(part, plate.layers) == []


def _row(name, minutes, grams=5.0, support=0.0, **kw):
    return {"name": name, "time_s": minutes * 60, "filament_g": grams, "support_g": support, "warnings": [],
            "height_mm": 10, "narrowest_side_mm": 20, "stands": "flat", "mid_air_starts": [], **kw}


def test_recommends_only_what_nothing_else_beats():
    out = o.compute([_row(o.AS_IT_STANDS, 20, 6, 2), _row("upside down", 10)], None)
    assert out["recommended"] == "upside down" and "**upside down ★**" in out["table_markdown"]
    out = o.compute([_row(o.AS_IT_STANDS, 20), _row("upside down", 20)], None)
    assert out["headline"].startswith("Keep it as it stands")


def test_a_trade_off_is_left_to_the_user_unless_a_goal_settles_it():
    rows = [_row(o.AS_IT_STANDS, 10, 6, 2), _row("upside down", 20)]
    out = o.compute(copy.deepcopy(rows), None)
    assert out["recommended"] is None
    assert out["tradeoff"] == {"least_support": "upside down", "fastest": o.AS_IT_STANDS, "least_filament": "upside down"}
    assert o.compute(copy.deepcopy(rows), "fastest")["recommended"] == o.AS_IT_STANDS
    assert o.compute(copy.deepcopy(rows), "least_support")["recommended"] == "upside down"


@pytest.mark.parametrize("flaw", [{"mid_air_starts": [3.2]}, {"stands": "edge_or_corner"}, {"height_mm": 101},
                                  {"warnings": [{"message": "floating"}]}])
def test_a_way_up_with_a_problem_is_never_recommended_over_a_sound_one(flaw):
    out = o.compute([_row(o.AS_IT_STANDS, 20), _row("upside down", 10, 2, **flaw)], "fastest")
    assert out["recommended"] == o.AS_IT_STANDS
    assert o.compute([_row(o.AS_IT_STANDS, 20, **flaw), _row("upside down", 9, stands="edge_or_corner")],
                     "fastest")["recommended"] is None


def test_a_warning_every_way_up_gets_does_not_count_against_any():
    hot = {"message": "bed_temperature_too_high_than_filament"}
    out = o.compute([_row(o.AS_IT_STANDS, 20, warnings=[hot]), _row("upside down", 10, warnings=[hot])], None)
    assert out["recommended"] == "upside down" and out["warnings_every_way_up"] == [hot]


# --- The orchestration, against a small stand-in for OrcaSlicer ------------------------------

class FakeOrca:
    """Turns, drops and slices one part as the build does, and logs what a slice was made with."""

    def __init__(self, obj, auto=None, on_slice=None):
        self.objects, self.auto, self.on_slice = [obj], auto, on_slice
        self.config = {"enable_support": "0", "support_type": "tree(manual)", "printable_area": "0x0,200x0,200x200,0x200",
                       "printable_height": "200"}
        self.slices, self.notes, self.state = [], [], "idle"

    async def __aenter__(self): return self
    async def __aexit__(self, *a): return None
    async def get_status(self): return {"plates": {"current": 0}, "slice_result_valid": True}
    async def get_objects(self): return {"objects": copy.deepcopy(self.objects)}
    async def get_config(self, keys): return {k: self.config[k] for k in keys}
    async def put_config(self, changes): self.config |= changes; return {"applied": list(changes), "errors": {}}
    async def restore_config(self, snapshot): self.config |= snapshot
    async def job_status(self): return {"idle": True}
    async def post_note(self, kind, text, *a): self.notes.append(text)
    async def slice_status(self): return {"state": self.state, "stats": {"estimated_time_seconds": 600, "filament_used_g": 4.0}}
    async def cancel_slice(self): self.state = "idle"
    async def get_gcode(self): return (";LAYER_CHANGE\n;Z:0.2\n;HEIGHT:0.2\n; printing object p id:0 copy 0\n;TYPE:Outer wall\n"
                                       "M83\nG1 X0 Y0\nG1 X9 Y0 E1\nG1 X9 Y9 E1\nG1 X0 Y9 E1\nG1 X0 Y0 E1\n").encode()

    async def orient(self):
        if self.auto:
            self.objects[0]["transform"]["rotation"] = list(self.auto)

    async def transform_object(self, i, translate, rotate):
        t = self.objects[0]["transform"]
        t["rotation"] = [a + b for a, b in zip(t["rotation"], rotate)]
        t["offset"] = [a + b for a, b in zip(t["offset"], translate)]

    async def slice(self):
        self.slices.append((list(self.objects[0]["transform"]["rotation"]), dict(self.config)))
        if self.on_slice:
            await self.on_slice(self)
        self.state = "done"
        return {}


def _use(monkeypatch, fake):
    monkeypatch.setattr(srv, "_client", lambda: fake)
    return copy.deepcopy(fake.objects), dict(fake.config)


def _assert_back(fake, before):
    objects, config = before
    for a, b in zip(fake.objects, objects):
        assert a["transform"]["rotation"] == pytest.approx(b["transform"]["rotation"])
        assert a["transform"]["offset"] == pytest.approx(b["transform"]["offset"])
    assert fake.config == config


async def test_slices_each_way_up_with_automatic_supports_and_puts_everything_back(monkeypatch):
    fake = FakeOrca(_obj(rotation=(0, 0, 30)), auto=[45, 0, 0])
    before = _use(monkeypatch, fake)
    out = await srv.compare_orientations(7)
    assert [r["name"] for r in out["ways_up"]] == [o.AS_IT_STANDS, "auto-orient", *list(o.TURNS)[1:]]
    assert all(c["enable_support"] == "1" and c["support_type"] == "tree(auto)" for _, c in fake.slices)
    assert out["restored"] is True and out["auto_orient_picks"] == "auto-orient"
    assert fake.notes == ["Tried 7 ways up · part put back"]
    _assert_back(fake, before)
    # what the reply says to pass to transform_object gives the rotation that was sliced
    for row, (sliced, _) in list(zip(out["ways_up"], fake.slices))[1:]:
        applied = [a + b for a, b in zip([0, 0, 30], row["apply"]["rotate"])]
        assert _close(o.rotation_matrix([round(v, 3) for v in applied]), o.rotation_matrix([round(v, 3) for v in sliced]))


async def test_auto_orient_agreeing_with_a_side_is_not_sliced_twice(monkeypatch):
    fake = FakeOrca(_obj(), auto=[90, 0, 0])
    _use(monkeypatch, fake)
    out = await srv.compare_orientations(7)
    assert out["auto_orient_picks"] == "front side down" and len(fake.slices) == 6


async def test_a_refused_slice_is_a_row_and_says_when_it_runs_off_the_bed(monkeypatch):
    async def refuse(fake):
        raise Validation("slice_not_started")
    fake = FakeOrca(_obj((300, 20, 10)), on_slice=refuse)
    before = _use(monkeypatch, fake)
    out = await srv.compare_orientations(7)
    assert out["headline"] == "It did not slice any way up."
    assert {r["error"] for r in out["ways_up"]} == {"runs off the bed where it is"}
    _assert_back(fake, before)


async def test_put_back_when_the_app_cancels_the_call(monkeypatch):
    async def hang(fake):
        if len(fake.slices) == 3:
            fake.state = "slicing"
            await asyncio.sleep(60)
    fake = FakeOrca(_obj(), on_slice=hang)
    before = _use(monkeypatch, fake)
    task = asyncio.create_task(srv.compare_orientations(7))
    while len(fake.slices) < 3:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    _assert_back(fake, before)
    assert fake.state == "idle"


async def test_out_of_time_lists_what_was_not_tried(monkeypatch):
    clock = [0.0]

    async def slow(fake):
        clock[0] += 100
    fake = FakeOrca(_obj(), on_slice=slow)
    before = _use(monkeypatch, fake)
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "time", lambda real=loop.time: real() + clock[0])
    out = await srv.compare_orientations(7, max_seconds=180)
    assert len(out["ways_up"]) == 2 and len(out["not_tried"]) == 4 and "Not tried" in out["headline"]
    _assert_back(fake, before)


@pytest.mark.parametrize("change,error", [({"instances": 2}, "several_copies"), ({"plate": 1}, "not_on_current_plate"),
                                          ({"id": 8}, "unknown_object")])
async def test_refuses_what_it_could_not_put_back_or_slice(monkeypatch, change, error):
    fake = FakeOrca(_obj() | change)
    _use(monkeypatch, fake)
    assert (await srv.compare_orientations(7))["error"] == error
    assert not fake.slices


async def test_transform_object_keeps_a_turned_part_on_the_bed(monkeypatch):
    fake, sent = FakeOrca(_obj()), []

    async def record(i, translate, rotate, scale):
        sent.append(translate)
        return {}
    fake.transform_object = record
    _use(monkeypatch, fake)
    await srv.transform_object(7, rotate=[90, 0, 0])
    await srv.transform_object(7, rotate=[90, 0, 0], translate=[5, 0, 1])  # a height the caller chose stays
    await srv.transform_object(7, translate=[5, 0, 0])
    assert sent == [[0, 0, pytest.approx(18)], [5, 0, 1], [5, 0, 0]]
