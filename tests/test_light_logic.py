"""Tests for light_logic (no Home Assistant needed)."""

import importlib.util
import pathlib
import sys

_path = pathlib.Path(__file__).parents[1] / "custom_components" / "acinfinity_ble" / "light_logic.py"
_spec = importlib.util.spec_from_file_location("light_logic", _path)
ll = importlib.util.module_from_spec(_spec)
sys.modules["light_logic"] = ll
_spec.loader.exec_module(ll)

H = 60


def test_is_lit_over_midnight():
    assert ll.is_lit(13 * H, 13 * H, 1 * H)
    assert ll.is_lit(0, 13 * H, 1 * H)
    assert not ll.is_lit(1 * H, 13 * H, 1 * H)
    assert not ll.is_lit(12 * H + 59, 13 * H, 1 * H)
    assert ll.is_lit(7 * H, 6 * H, 18 * H) and not ll.is_lit(18 * H, 6 * H, 18 * H)


def test_targets():
    t = ll.target_for("12_12", 13 * H)
    assert (t.mode, t.on, t.off) == ("schedule", 13 * H, 1 * H) and t.describe() == "13:00–01:00"
    assert ll.target_for("18_6", 6 * H).off == 0
    assert ll.target_for("20_4", 22 * H).off == 18 * H
    assert ll.target_for("off", 0).mode == "off"
    assert ll.target_for("24_0", 0).mode == "on"
    assert ll.target_for("custom", 13 * H, 2 * H).off == 2 * H


def test_guard_same_schedule_always_ok():
    t = ll.Target("schedule", 13 * H, 1 * H)
    for now in range(0, ll.DAY, 7):
        assert ll.switch_now_problem(t, t, now) is None


def test_guard_blocks_light_in_dark_period():
    cur = ll.Target("schedule", 13 * H, 1 * H)
    new = ll.Target("schedule", 5 * H, 23 * H)  # 18/6 from 05:00
    p = ll.switch_now_problem(cur, new, 6 * H)  # 06:00: dark now, would be lit
    assert p and "Dunkelphase" in p
    # 12/12 -> 18/6 keeping 13:00 start: at 15:00 both lit -> fine
    assert ll.switch_now_problem(cur, ll.target_for("18_6", 13 * H), 15 * H) is None
    # but at 02:00 the new window (13-07) would switch the light on
    assert ll.switch_now_problem(cur, ll.target_for("18_6", 13 * H), 2 * H)
    # switching to off while lit is refused, while dark it is fine
    assert ll.switch_now_problem(cur, ll.Target("off"), 15 * H)
    assert ll.switch_now_problem(cur, ll.Target("off"), 5 * H) is None
    assert ll.switch_now_problem(None, cur, 5 * H)


def test_recommended_program():
    assert ll.recommended_program("late_flower", False) == "12_12"
    assert ll.recommended_program("late_flower", True) == "20_4"
    assert ll.recommended_program("vegetative", False) == "18_6"
    assert ll.recommended_program("drying", True) == "off"


def test_shift_keeps_dark_length_and_reaches_target():
    on, off, target = 13 * H, 1 * H, 22 * H
    steps = 0
    while (nxt := ll.shift_step(on, off, target, 30)) is not None:
        assert ll.light_minutes(*nxt) == 12 * H
        on, off = nxt
        steps += 1
    assert on == target and steps == 18  # 9 h later in 30 min steps


def test_shift_direction_and_clamp():
    # 13:00 -> 11:00 is 2 h earlier, not 22 h later
    assert ll.shift_step(13 * H, 1 * H, 11 * H, 30) == (12 * H + 30, 0 * H + 30)
    assert ll.shift_step(13 * H, 1 * H, 13 * H, 30) is None
    assert ll.shift_step(13 * H, 1 * H, 20 * H, 500) == (14 * H, 2 * H)  # clamped to 60


def test_shift_written_in_light_phase_never_switches():
    # at SHIFT_DELAY after light on, old and new window are both lit
    for on in range(0, ll.DAY, 30):
        off = (on + 12 * H) % ll.DAY
        now = (on + ll.SHIFT_DELAY) % ll.DAY
        for target in (on - 300, on + 300):
            new = ll.shift_step(on, off, target % ll.DAY, 60)
            assert ll.switch_now_problem(ll.Target("schedule", on, off), ll.Target("schedule", *new), now) is None


def test_coolest_start():
    flat = {h: 19.4 for h in range(24)}
    start, info = ll.coolest_start(flat, 12)
    assert start is None and info["gain"] == 0
    summer = {h: 22 + 6 * (1 if 9 <= h < 21 else 0) for h in range(24)}  # warm by day
    start, info = ll.coolest_start(summer, 12)
    assert start == 21 * H and info["gain"] >= 5
    assert ll.coolest_start({1: 2.0}, 12)[0] is None


def test_parse_and_format():
    assert ll.parse_hhmm("13:00") == 780 and ll.parse_hhmm("01:30:00") == 90
    assert ll.fmt(1500) == "01:00"
