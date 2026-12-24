"""Climate control decisions. Pure Python, no Home Assistant imports.

Every cycle `decide()` gets the readings of the controlled space ("inside"),
of the air the exhaust draws in ("outside", German "Raum") and the settings,
and returns what the exhaust fan and the dehumidifier should do, plus a human
readable reason.

Principles:
- The exhaust only runs above its minimum when there is a reason: CO2 too low
  (only while the light is on), too warm, or too humid. And only if the
  outside air actually helps: cooler, drier in absolute terms (g/m3), or richer in CO2.
- Too cold or too dry pulls the fan back to its minimum, unless a hard limit
  (too hot, or humidity above the maximum while the outside air is drier) needs it.
- The fan moves at most one step per call. The caller limits the call rate.
- A hold band around each limit prevents hunting.
- The dehumidifier runs when it is too humid. With energy saving (default) the
  fan goes first: the dehumidifier only starts if the outside air is not drier,
  if the fan has been at its maximum for FAN_MAX_WAIT, or in an emergency
  (RH_EMERGENCY above the humidity maximum). A low VPD alone never starts it.
- Dew point protection (default on): the space cools towards the outside air
  temperature when the light goes off (night minimum if no outside sensor).
  If the inside dew point gets within DEW_MARGIN of it, water could condense
  on cool surfaces, so this counts like humidity above the maximum. It works
  ahead of time, without knowing the light schedule.
- Exhaust after-run: while the dehumidifier pauses after switching off, the
  exhaust goes straight to its maximum, but only if the outside air is
  measurably drier and it is not too cold.
- Compressor protection: once switched, the dehumidifier keeps its state for
  DEHUM_MIN_ON (on) or DEHUM_MIN_OFF (off), emergencies included. A compressor
  restarted too soon starts against pressure and draws a large inrush current.
- At night the exhaust never goes below fan_min_night, so the air keeps moving.
- Emergency mode: without humidity or temperature values for BLIND_DELAY the
  exhaust goes to its maximum and the dehumidifier cycles BLIND_ON / BLIND_OFF.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math

# phase key -> defaults. Users can change every value afterwards.
# Each VPD target corresponds (at 25 degC, leaf 1.5 degC cooler) to a humidity
# a few percent below rh_max, so the two settings do not work against each
# other. Condensation is handled by the dew point protection, which allows a
# less strict rh_max in flower and saves dehumidifier energy.
PHASES: dict[str, dict[str, float]] = {
    # Seedling and cutting: no published table, high humidity for rooting.
    "seedling": {"vpd_target": 0.6, "rh_max": 80, "temp_max": 27, "temp_min_day": 22, "temp_min_night": 20},
    "cutting": {"vpd_target": 0.5, "rh_max": 85, "temp_max": 27, "temp_min_day": 22, "temp_min_night": 20},
    # The other phases follow common precision-irrigation tables: temperature and
    # humidity ranges per stage. vpd_target is the LEAF VPD (leaf_offset 1.5) at the
    # middle of those ranges; nights may fall 2 degC below the day minimum.
    "vegetative": {"vpd_target": 0.8, "rh_max": 75, "temp_max": 27.5, "temp_min_day": 22, "temp_min_night": 20},
    "early_flower": {"vpd_target": 0.9, "rh_max": 72, "temp_max": 27.5, "temp_min_day": 25.5, "temp_min_night": 23.5},
    "mid_flower": {"vpd_target": 0.85, "rh_max": 70, "temp_max": 26.5, "temp_min_day": 24, "temp_min_night": 22},
    "late_flower": {"vpd_target": 0.9, "rh_max": 60, "temp_max": 22, "temp_min_day": 18.5, "temp_min_night": 16.5},
    # Drying the harvest ("60/60"): about 18-20 degC and 55-62 % in the dark.
    # VPD, leaf offset and CO2 do not apply; humidity is kept between
    # DRY_RH_FLOOR and rh_max.
    "drying": {"vpd_target": 0.9, "rh_max": 62, "temp_max": 21, "temp_min_day": 16, "temp_min_night": 16},
}
DEFAULT_PHASE = "vegetative"

VPD_BAND = 0.1  # kPa around the target before acting
RH_HOLD = 3.0  # % below rh_max where a running action is held
TEMP_HOLD = 1.0  # degC below temp_max where a running fan is held
CO2_HOLD = 100.0  # ppm above co2_min where a running fan is held
AH_MARGIN = 0.5  # g/m3: outside air must be at least this much drier to help
TEMP_MARGIN = 0.5  # degC: outside air must be at least this much cooler to help
CO2_MARGIN = 50.0  # ppm: outside air must have at least this much more CO2
RH_EMERGENCY = 5.0  # % above rh_max: dehumidifier at once, even when saving energy
DEW_MARGIN = 2.0  # degC the inside dew point must stay below the coldest expected temperature
DEW_EMERGENCY = 0.5  # degC: condensation is imminent
FAN_MAX_WAIT = 600  # s the fan must run at its maximum before the dehumidifier helps (saving)
DEHUM_MIN_ON = 900  # s a started dehumidifier keeps running
DEHUM_MIN_OFF = 360  # s a stopped dehumidifier stays off (compressor pause)
AFTER_RUN_SLACK = 120  # s the after-run may start later than the switch-off and still count
BLIND_DELAY = 600  # s without inside values before emergency mode starts
BLIND_ON = 1200  # s dehumidifier on per cycle in emergency mode
BLIND_OFF = 1200  # s dehumidifier off per cycle in emergency mode
DRY_RH_FLOOR = 55.0  # % drying: below this the harvest dries too fast


def saturation_vapour_pressure(temp_c: float) -> float:
    """kPa (Tetens/Magnus)."""
    return 0.61078 * math.exp(17.27 * temp_c / (temp_c + 237.3))


def leaf_vpd(temp_c: float, rh: float, leaf_offset: float) -> float:
    """VPD between leaf (air minus offset) and air, kPa."""
    return saturation_vapour_pressure(temp_c - leaf_offset) - saturation_vapour_pressure(temp_c) * rh / 100


def dew_point(temp_c: float, rh: float) -> float:
    """degC (Magnus)."""
    gamma = math.log(max(rh, 0.1) / 100) + 17.27 * temp_c / (temp_c + 237.3)
    return 237.3 * gamma / (17.27 - gamma)


def absolute_humidity(temp_c: float, rh: float) -> float:
    """g/m3."""
    return 2165.0 * saturation_vapour_pressure(temp_c) * rh / 100 / (temp_c + 273.15)


@dataclass
class Readings:
    inside_temp: float | None
    inside_rh: float | None
    outside_temp: float | None = None
    outside_rh: float | None = None
    inside_co2: float | None = None
    outside_co2: float | None = None
    light_on: bool | None = None  # None: unknown, treated as day
    fan_speed: int | None = None
    dehumidifier_on: bool | None = None
    fan_at_max_seconds: float = 0.0  # how long the fan has been at its maximum
    dehumidifier_seconds: float | None = None  # time in its current state, None: unknown
    missing_seconds: float = 0.0  # how long the inside values have been missing


@dataclass
class Settings:
    vpd_target: float
    rh_max: float
    temp_max: float
    temp_min_day: float
    temp_min_night: float
    fan_min: int = 0
    fan_max: int = 8
    fan_min_night: int = 0
    co2_min: float = 600
    leaf_offset: float = 1.5
    energy_saving: bool = True
    dew_protection: bool = True
    drying: bool = False


@dataclass
class Decision:
    fan_speed: int | None  # None: leave the fan alone
    dehumidifier_on: bool | None  # None: leave it alone
    reason: str
    details: dict = field(default_factory=dict)


def _minutes(seconds: float) -> str:
    return f"{max(1, math.ceil(seconds / 60))} min"


def _emergency_mode(r: Readings, s: Settings) -> Decision:
    """No inside values: decide blind."""
    if r.missing_seconds < BLIND_DELAY:
        return Decision(
            None, None,
            f"Innenwerte fehlen seit {_minutes(r.missing_seconds)} – keine Änderung, "
            f"Notbetrieb ab {BLIND_DELAY // 60} min",
            {"emergency_mode": False},
        )
    why = f"Notbetrieb: keine Innenwerte seit {_minutes(r.missing_seconds)}"
    fan: int | None = None
    if r.fan_speed is None:
        why += " → Abluft-Stufe unbekannt"
    else:
        fan = s.fan_max
        why += f" → Abluft {r.fan_speed} → {fan}" if fan != r.fan_speed else f" → Abluft bleibt auf Maximum {fan}"
    dehum: bool | None = None
    if r.dehumidifier_on is not None:
        secs = r.dehumidifier_seconds if r.dehumidifier_seconds is not None else math.inf
        limit = BLIND_ON if r.dehumidifier_on else BLIND_OFF
        dehum = (not r.dehumidifier_on) if secs >= limit else r.dehumidifier_on
        why += (" | Entfeuchter an" if dehum else " | Entfeuchter aus") + f" (Takt {BLIND_ON // 60}/{BLIND_OFF // 60} min)"
    return Decision(
        None if fan is None or fan == r.fan_speed else fan,
        None if dehum is None or dehum == r.dehumidifier_on else dehum,
        why,
        {"emergency_mode": True},
    )


def decide(r: Readings, s: Settings) -> Decision:
    if r.inside_temp is None or r.inside_rh is None:
        return _emergency_mode(r, s)

    day = r.light_on is not False
    fan_min = s.fan_min if day else max(s.fan_min, s.fan_min_night)
    fan_min = min(fan_min, s.fan_max)
    temp_min = s.temp_min_day if day else s.temp_min_night
    # a cut plant does not transpire: no leaf offset, no VPD rules while drying
    vpd = leaf_vpd(r.inside_temp, r.inside_rh, 0.0 if s.drying else s.leaf_offset)
    ah_inside = absolute_humidity(r.inside_temp, r.inside_rh)
    outside_known = r.outside_temp is not None and r.outside_rh is not None
    ah_outside = absolute_humidity(r.outside_temp, r.outside_rh) if outside_known else None

    # Does fresh air help? Unknown outside values: assume the usual case (yes) for heat and humidity.
    outside_cooler = r.outside_temp is None or r.outside_temp < r.inside_temp - TEMP_MARGIN
    outside_drier = ah_outside is None or ah_outside < ah_inside - AH_MARGIN
    outside_co2_richer = r.outside_co2 is None or (r.inside_co2 is not None and r.outside_co2 > r.inside_co2 + CO2_MARGIN)

    up: list[str] = []  # reasons to raise the fan
    hold: list[str] = []  # reasons to keep it where it is
    hard_up = False  # up reasons that also beat "too cold/too dry"

    # heat
    if r.inside_temp > s.temp_max and outside_cooler:
        up.append(f"zu warm {r.inside_temp:.1f} > {s.temp_max:.1f} °C")
        hard_up = True
    elif r.inside_temp > s.temp_max - TEMP_HOLD and outside_cooler:
        hold.append(f"Temperatur nahe Maximum ({r.inside_temp:.1f} °C)")
    elif r.inside_temp > s.temp_max:
        hold.append("zu warm, aber Raum nicht kühler")

    # dew point: how close to condensation once the space cools down
    dew = dew_point(r.inside_temp, r.inside_rh)
    # without the light the space cools towards the outside air, hardly below it
    cold_ref = r.outside_temp if r.outside_temp is not None else s.temp_min_night
    dew_limit = cold_ref - DEW_MARGIN
    dew_risk = s.dew_protection and dew > dew_limit
    dew_near = s.dew_protection and dew > dew_limit - 1.0
    dew_emergency = s.dew_protection and dew > cold_ref - DEW_EMERGENCY

    # humidity (above the maximum, or too close to the dew point)
    too_humid_rh = r.inside_rh > s.rh_max or dew_risk
    too_humid_vpd = vpd < s.vpd_target - VPD_BAND and not s.drying
    if (too_humid_rh or too_humid_vpd) and outside_drier:
        if dew_risk and r.inside_rh <= s.rh_max:
            up.append(f"Taupunkt {dew:.1f} °C zu nah an {cold_ref:.1f} °C, Raumluft trockener")
            hard_up = True
        elif too_humid_rh:
            up.append(f"Luftfeuchte {r.inside_rh:.0f} % > {s.rh_max:.0f} %, Raumluft trockener")
            hard_up = True
        else:
            up.append(f"VPD {vpd:.2f} < {s.vpd_target:.2f} kPa, Raumluft trockener")
    elif (r.inside_rh > s.rh_max - RH_HOLD or (vpd < s.vpd_target and not s.drying) or dew_near) and outside_drier:
        hold.append(f"Feuchte nahe Grenze (VPD {vpd:.2f} kPa)")

    # too dry, and the outside air holds more water: fresh air helps
    outside_wetter = ah_outside is not None and ah_outside > ah_inside + AH_MARGIN and not s.drying
    if vpd > s.vpd_target + VPD_BAND and outside_wetter:
        up.append(f"zu trocken (VPD {vpd:.2f} > {s.vpd_target:.2f} kPa), Raumluft feuchter")
    elif vpd > s.vpd_target and outside_wetter:
        hold.append(f"eher trocken (VPD {vpd:.2f} kPa), Raumluft feuchter")

    # CO2, only with light
    if day and not s.drying and r.inside_co2 is not None and outside_co2_richer:
        if r.inside_co2 < s.co2_min:
            up.append(f"CO2 {r.inside_co2:.0f} < {s.co2_min:.0f} ppm")
        elif r.inside_co2 < s.co2_min + CO2_HOLD:
            hold.append(f"CO2 nahe Minimum ({r.inside_co2:.0f} ppm)")

    # brakes
    brakes: list[str] = []
    if r.inside_temp < temp_min and outside_cooler:
        brakes.append(f"zu kalt {r.inside_temp:.1f} < {temp_min:.1f} °C")
    too_dry_drying = s.drying and r.inside_rh < DRY_RH_FLOOR
    if too_dry_drying:
        brakes.append(f"zu trocken für Trocknung ({r.inside_rh:.0f} % < {DRY_RH_FLOOR:.0f} %)")
    elif vpd > s.vpd_target + VPD_BAND and not too_humid_rh and outside_drier and not s.drying:
        brakes.append(f"zu trocken (VPD {vpd:.2f} > {s.vpd_target:.2f} kPa)")

    # fan
    fan_target: int | None = None
    current = r.fan_speed
    if current is not None:
        if brakes and not hard_up:
            fan_target, why = fan_min, "; ".join(brakes)
        elif up:
            fan_target, why = current + 1, "; ".join(up)
        elif hold:
            fan_target, why = current, "; ".join(hold)
        else:
            fan_target, why = fan_min, "kein Grund für Abluft"
        # one step per call, towards the target clamped to the user's bounds
        desired = max(fan_min, min(s.fan_max, fan_target))
        fan_target = current + (desired > current) - (desired < current)
        if fan_target > current:
            why += f" → Abluft {current} → {fan_target}"
        elif fan_target < current:
            why += f" → Abluft {current} → {fan_target}"
        elif up and current >= s.fan_max:
            why += f" → Abluft bleibt auf Maximum {current}"
        else:
            why += f" → Abluft bleibt auf {current}"
    else:
        why = "Abluft-Stufe unbekannt"

    # dehumidifier
    dehum: bool | None = None
    dehum_note = ""
    if r.dehumidifier_on is not None and s.energy_saving:
        emergency = r.inside_rh >= s.rh_max + RH_EMERGENCY or dew_emergency
        # the after-run already had the fan at its maximum for (almost) the whole
        # compressor pause: no need to wait another FAN_MAX_WAIT on top of it
        after_run_done = (
            r.dehumidifier_on is False
            and r.dehumidifier_seconds is not None
            and r.dehumidifier_seconds >= DEHUM_MIN_OFF
            and r.fan_speed is not None
            and r.fan_speed >= s.fan_max
            and r.fan_at_max_seconds >= max(DEHUM_MIN_OFF, r.dehumidifier_seconds) - AFTER_RUN_SLACK
        )
        fan_cannot_help = (
            not outside_drier
            or r.fan_speed is None
            or (r.fan_speed >= s.fan_max and r.fan_at_max_seconds >= FAN_MAX_WAIT)
            or after_run_done
        )
        if emergency:
            dehum_note = (
                f"Notfall: Taupunkt {dew:.1f} °C fast bei {cold_ref:.1f} °C"
                if dew_emergency
                else f"Notfall: {r.inside_rh:.0f} % ≥ {s.rh_max + RH_EMERGENCY:.0f} %"
            )
            dehum = True
        elif too_humid_rh and fan_cannot_help:
            dehum = True
            dehum_note = (
                "Raumluft nicht trockener" if not outside_drier
                else "Nachlauf reicht nicht" if after_run_done and r.fan_at_max_seconds < FAN_MAX_WAIT
                else "Abluft reicht nicht"
            )
        elif r.inside_rh < s.rh_max - RH_HOLD and not dew_near:
            dehum = False
        else:
            dehum = r.dehumidifier_on
            if too_humid_rh and not r.dehumidifier_on:
                dehum_note = "Strom sparen: erst Abluft"
    elif r.dehumidifier_on is not None:
        if too_humid_rh or too_humid_vpd:
            dehum = True
        elif r.inside_rh < s.rh_max - RH_HOLD and vpd >= s.vpd_target and not dew_near:
            dehum = False
        else:
            dehum = r.dehumidifier_on
    if too_dry_drying and dehum and not dew_emergency:
        dehum, dehum_note = False, "zu trocken für Trocknung"
    # compressor protection, emergencies included
    secs = r.dehumidifier_seconds
    if secs is not None and dehum is not None and dehum != r.dehumidifier_on:
        if r.dehumidifier_on and secs < DEHUM_MIN_ON:
            dehum, dehum_note = True, f"Mindestlaufzeit, aus in {_minutes(DEHUM_MIN_ON - secs)}"
        elif not r.dehumidifier_on and secs < DEHUM_MIN_OFF:
            wanted = dehum_note or "zu feucht"
            dehum, dehum_note = False, f"{wanted}; Kompressorpause, an in {_minutes(DEHUM_MIN_OFF - secs)}"
    # exhaust after-run: when the dehumidifier stops, the water on its cold coil
    # evaporates again and its heat is gone, so humidity jumps within minutes.
    # During the compressor pause the exhaust goes straight to its maximum, but
    # only if the outside air is measurably drier and it is not too cold.
    switching_off = r.dehumidifier_on is True and dehum is False
    in_pause = (
        r.dehumidifier_on is False
        and r.dehumidifier_seconds is not None
        and r.dehumidifier_seconds < DEHUM_MIN_OFF
    )
    really_drier = ah_outside is not None and ah_outside < ah_inside - AH_MARGIN
    after_run = (
        (switching_off or in_pause)
        and really_drier
        and not s.drying
        and r.inside_temp >= temp_min
        and current is not None
    )
    if after_run:
        fan_target = s.fan_max
        why = "Abluft-Nachlauf nach dem Entfeuchter, Raumluft trockener"
        why += (
            f" → Abluft {current} → {fan_target}" if fan_target != current
            else f" → Abluft bleibt auf Maximum {current}"
        )
    dehum_text = {True: "Entfeuchter an", False: "Entfeuchter aus", None: ""}[dehum]
    if dehum_note:
        dehum_text += f" ({dehum_note})"
    elif dehum and not outside_drier and (too_humid_rh or too_humid_vpd):
        dehum_text += " (Raumluft nicht trockener)"

    reason = why + (f" | {dehum_text}" if dehum_text else "")
    details = {
        "day": day,
        "leaf_vpd": round(vpd, 2),
        "dew_point": round(dew, 1),
        "dew_limit": round(dew_limit, 1) if s.dew_protection else None,
        "abs_humidity_inside": round(ah_inside, 2),
        "abs_humidity_outside": round(ah_outside, 2) if ah_outside is not None else None,
        "outside_cooler": outside_cooler,
        "outside_drier": outside_drier,
        "outside_co2_richer": outside_co2_richer,
        "temp_min": temp_min,
        "fan_min": fan_min,
        "emergency_mode": False,
        "up": up,
        "hold": hold,
        "brakes": brakes,
        "after_run": after_run,
    }
    return Decision(
        None if current is None or fan_target == current else fan_target,
        None if dehum is None or dehum == r.dehumidifier_on else dehum,
        reason,
        details,
    )
