"""Light schedule decisions. Pure Python, no Home Assistant imports.

The schedule itself always runs on the controller (block 0x17: on and off
time). Home Assistant only writes the times, so the light keeps its rhythm
when Home Assistant or Bluetooth are down.

Times are minutes after midnight (0-1439).
"""

from __future__ import annotations

from dataclasses import dataclass

DAY = 1440

# program key -> hours of light, None for the special programs
PROGRAMS: dict[str, int | None] = {
    "18_6": 18,
    "12_12": 12,
    "20_4": 20,
    "24_0": None,  # port mode On
    "off": None,  # port mode Off (drying)
    "custom": None,  # on and off time as set
}
LIGHT_HOURS = {k: v for k, v in PROGRAMS.items() if v is not None}

SHIFT_DELAY = 90  # min after light on when a daily shift step is written
SHIFT_STEP_MAX = 60  # min, keeps both old and new window lit at SHIFT_DELAY


def fmt(minutes: int) -> str:
    minutes %= DAY
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_hhmm(text: str) -> int:
    hours, minutes = text.strip().split(":")[:2]
    value = int(hours) * 60 + int(minutes)
    if not 0 <= value < DAY:
        raise ValueError(f"invalid time {text}")
    return value


def is_lit(now: int, on: int, off: int) -> bool:
    """Inside the light window [on, off), which may run past midnight."""
    if on == off:
        return False
    if on < off:
        return on <= now < off
    return now >= on or now < off


def light_minutes(on: int, off: int) -> int:
    return (off - on) % DAY


@dataclass
class Target:
    """What the controller port should be set to."""

    mode: str  # "schedule", "on" or "off"
    on: int | None = None
    off: int | None = None

    def describe(self) -> str:
        if self.mode == "schedule":
            return f"{fmt(self.on)}–{fmt(self.off)}"
        return {"on": "dauerhaft an", "off": "aus"}[self.mode]


def target_for(program: str, on: int, off: int | None = None) -> Target:
    if program == "off":
        return Target("off")
    if program == "24_0":
        return Target("on")
    if program == "custom":
        if off is None or off == on:
            raise ValueError("custom program needs a different off time")
        return Target("schedule", on, off)
    if program not in LIGHT_HOURS:
        raise ValueError(f"unknown program {program}")
    return Target("schedule", on, (on + LIGHT_HOURS[program] * 60) % DAY)


def lit_under(target: Target, now: int) -> bool:
    if target.mode == "on":
        return True
    if target.mode == "off":
        return False
    return is_lit(now, target.on, target.off)


def switch_now_problem(current: Target | None, new: Target, now: int) -> str | None:
    """A reason not to write now, or None.

    Writing must not switch the light on or off at once: switching it on would
    break the dark period of a flowering plant, switching it off would cut the
    day unexpectedly. Changes that keep the light state as it is are fine; the
    controller follows the new times from the next switching point on.
    """
    if current is None:
        return "aktueller Zeitplan unbekannt"
    before, after = lit_under(current, now), lit_under(new, now)
    if before == after:
        return None
    if after:
        return f"das Licht ginge jetzt ({fmt(now)}) sofort an und würde die Dunkelphase unterbrechen"
    return f"das Licht ginge jetzt ({fmt(now)}) sofort aus"


def recommended_program(phase: str, autoflower: bool) -> str:
    if phase == "drying":
        return "off"
    if phase in ("early_flower", "mid_flower", "late_flower"):
        return "20_4" if autoflower else "12_12"
    return "20_4" if autoflower else "18_6"


def circular_delta(current: int, target: int) -> int:
    """Signed shortest distance in minutes from current to target (-720..720)."""
    d = (target - current) % DAY
    return d - DAY if d > DAY // 2 else d


def shift_step(on: int, off: int, target_on: int, step: int) -> tuple[int, int] | None:
    """Next (on, off) moving the window towards target_on by at most `step` minutes.

    On and off move together, so the dark period keeps its length. Written
    during the light phase (SHIFT_DELAY after light on) this never shortens a
    dark period: moving earlier ends today's light earlier, moving later ends it
    later. None when the target is reached.
    """
    step = max(1, min(step, SHIFT_STEP_MAX))
    delta = circular_delta(on, target_on)
    if delta == 0:
        return None
    move = max(-step, min(step, delta))
    return (on + move) % DAY, (off + move) % DAY


def coolest_start(hourly_means: dict[int, float], light_hours: int, min_gain: float = 0.5) -> tuple[int | None, dict]:
    """Start hour whose light window has the lowest mean room temperature.

    hourly_means: hour (0-23) -> mean room temperature. Returns (None, info)
    when the best window is less than `min_gain` degC cooler than the warmest,
    i.e. the time of day does not matter.
    """
    if len(hourly_means) < 24 or not 1 <= light_hours <= 23:
        return None, {"reason": "zu wenig Daten"}
    windows = {
        start: sum(hourly_means[(start + h) % 24] for h in range(light_hours)) / light_hours
        for start in range(24)
    }
    best = min(windows, key=windows.get)
    worst = max(windows, key=windows.get)
    gain = windows[worst] - windows[best]
    info = {"best_mean": round(windows[best], 2), "worst_mean": round(windows[worst], 2), "gain": round(gain, 2)}
    if gain < min_gain:
        info["reason"] = "Raumtemperatur über den Tag fast gleich"
        return None, info
    return best * 60, info
