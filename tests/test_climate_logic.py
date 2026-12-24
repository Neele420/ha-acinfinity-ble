"""Tests for climate_logic (no Home Assistant needed)."""

import importlib.util
import pathlib
import sys

_path = pathlib.Path(__file__).parents[1] / "custom_components" / "acinfinity_ble" / "climate_logic.py"
_spec = importlib.util.spec_from_file_location("climate_logic", _path)
c = importlib.util.module_from_spec(_spec)
sys.modules["climate_logic"] = c
_spec.loader.exec_module(c)


def settings(**kw):
    # dew point protection has its own tests below
    # fixed scenario limits, independent of the phase defaults
    base = dict(vpd_target=1.0, rh_max=70, temp_max=28, temp_min_day=23, temp_min_night=19, fan_min=0, fan_max=8, co2_min=600, leaf_offset=1.5, dew_protection=False)
    base.update(kw)
    return c.Settings(**base)


def readings(**kw):
    base = dict(inside_temp=25.0, inside_rh=60.0, outside_temp=20.0, outside_rh=60.0,
                inside_co2=800.0, outside_co2=1400.0, light_on=True, fan_speed=3, dehumidifier_on=False)
    base.update(kw)
    return c.Readings(**base)


def test_physics():
    assert abs(c.saturation_vapour_pressure(25) - 3.168) < 0.01
    assert abs(c.absolute_humidity(20, 100) - 17.3) < 0.2
    assert abs(c.leaf_vpd(25, 60, 0) - 1.27) < 0.01


def test_missing_inside_values():
    d = c.decide(readings(inside_temp=None), settings())
    assert d.fan_speed is None and d.dehumidifier_on is None


def test_too_hot_raises_fan_one_step():
    d = c.decide(readings(inside_temp=29.5, inside_rh=50), settings())
    assert d.fan_speed == 4, d


def test_too_hot_but_outside_warmer_does_nothing_for_heat():
    d = c.decide(readings(inside_temp=29.5, inside_rh=50, outside_temp=31, outside_rh=30, inside_co2=900), settings())
    assert d.fan_speed in (None, 2), d  # no reason to raise


def test_no_reason_goes_to_min():
    # VPD ~1.0 at 26 degC / 61 % with offset 1.5, CO2 fine
    d = c.decide(readings(inside_temp=26.0, inside_rh=61.0, inside_co2=900), settings(fan_min=1))
    assert d.fan_speed == 2, d


def test_co2_low_with_light_only():
    r = dict(inside_temp=26.0, inside_rh=61.0, inside_co2=500)
    assert c.decide(readings(**r), settings()).fan_speed == 4
    night = c.decide(readings(light_on=False, **r), settings(temp_min_night=19))
    assert night.fan_speed == 2


def test_co2_low_but_outside_poorer():
    d = c.decide(readings(inside_temp=26.0, inside_rh=61.0, inside_co2=500, outside_co2=450), settings())
    assert d.fan_speed == 2


def test_humid_outside_drier_fan_and_dehumidifier():
    d = c.decide(readings(inside_temp=25, inside_rh=75), settings())
    assert d.fan_speed == 4 and d.dehumidifier_on is True, d


def test_humid_outside_wetter_only_dehumidifier():
    # outside 24 degC / 90 % holds more water than inside 25 degC / 75 %
    d = c.decide(readings(inside_temp=25, inside_rh=75, outside_temp=24, outside_rh=90, inside_co2=900), settings(fan_min=1))
    assert d.dehumidifier_on is True and d.fan_speed == 2, d


def test_humid_outside_wetter_but_co2_low():
    d = c.decide(readings(inside_temp=25, inside_rh=75, outside_temp=24, outside_rh=90, inside_co2=500), settings())
    assert d.dehumidifier_on is True and d.fan_speed == 4, d


def test_hot_beats_cold_brake_and_dry_brake():
    d = c.decide(readings(inside_temp=30, inside_rh=30), settings())
    assert d.fan_speed == 4, d


def test_too_dry_brakes_co2():
    # outside air drier still: exhaust would dry further, so CO2 must wait
    d = c.decide(readings(inside_temp=26, inside_rh=35, outside_rh=30, inside_co2=500), settings())
    assert d.fan_speed == 2, d
    # outside air wetter than the dry inside air: exhaust helps, CO2 may raise it
    d = c.decide(readings(inside_temp=26, inside_rh=35, outside_rh=60, inside_co2=500), settings())
    assert d.fan_speed == 4, d


def test_too_cold_brakes():
    d = c.decide(readings(inside_temp=21, inside_rh=75, outside_temp=15, outside_rh=50), settings())
    # humidity above rh_max with drier outside air is a hard limit: still raise
    assert d.fan_speed == 4, d
    d = c.decide(readings(inside_temp=21, inside_rh=61, outside_temp=15, outside_rh=50, inside_co2=500), settings())
    assert d.fan_speed == 2, d


def test_bounds():
    hot = dict(inside_temp=30, inside_rh=50)
    assert c.decide(readings(fan_speed=8, **hot), settings()).fan_speed is None
    assert c.decide(readings(fan_speed=9, **hot), settings()).fan_speed == 8
    assert c.decide(readings(fan_speed=0, inside_temp=26, inside_rh=61, inside_co2=900), settings(fan_min=2)).fan_speed == 1


def test_hold_band():
    # 27.5 degC is within 1 degC below temp_max 28: a running fan is held
    d = c.decide(readings(inside_temp=27.5, inside_rh=64, inside_co2=900), settings())
    assert d.fan_speed is None and "bleibt auf 3" in d.reason, d


def test_dehumidifier_hysteresis():
    s = settings()
    # vpd above target, rh 55 < 70-3 -> off
    assert c.decide(readings(inside_temp=25, inside_rh=55, dehumidifier_on=True), s).dehumidifier_on is False
    # rh 68 between 67 and 70, vpd above target -> keep current
    on = c.decide(readings(inside_temp=27.5, inside_rh=68, dehumidifier_on=True), s)
    assert on.dehumidifier_on is None, on


def test_too_dry_outside_wetter_raises():
    d = c.decide(readings(inside_temp=26, inside_rh=35, outside_rh=60, inside_co2=900), settings())
    assert d.fan_speed == 4 and "Raumluft feuchter" in d.reason, d


def test_too_cold_beats_dry_benefit():
    d = c.decide(readings(inside_temp=21, inside_rh=35, outside_temp=15, outside_rh=90, inside_co2=900), settings())
    assert d.fan_speed == 2, d


def test_saving_fan_first():
    # 72 % > 70 %, below emergency 75 %, outside drier: only the fan
    d = c.decide(readings(inside_temp=25, inside_rh=72, inside_co2=900), settings())
    assert d.fan_speed == 4 and d.dehumidifier_on is None and "erst Abluft" in d.reason, d


def test_saving_dehumidifier_after_fan_at_max():
    r = dict(inside_temp=25, inside_rh=72, inside_co2=900, fan_speed=8)
    assert c.decide(readings(fan_at_max_seconds=300, **r), settings()).dehumidifier_on is None
    d = c.decide(readings(fan_at_max_seconds=601, **r), settings())
    assert d.dehumidifier_on is True and "Abluft reicht nicht" in d.reason, d


def test_saving_outside_wetter_uses_dehumidifier():
    d = c.decide(readings(inside_temp=25, inside_rh=72, outside_temp=24, outside_rh=90, inside_co2=900), settings())
    assert d.dehumidifier_on is True, d


def test_saving_emergency():
    d = c.decide(readings(inside_temp=25, inside_rh=75.5, inside_co2=900), settings())
    assert d.dehumidifier_on is True and "Notfall" in d.reason, d


def test_saving_low_vpd_alone_never_starts_dehumidifier():
    # VPD below target but RH under the maximum
    d = c.decide(readings(inside_temp=24, inside_rh=68, outside_temp=24, outside_rh=90, inside_co2=900), settings())
    assert d.dehumidifier_on is None, d
    d = c.decide(readings(inside_temp=24, inside_rh=68, outside_temp=24, outside_rh=90, inside_co2=900), settings(energy_saving=False))
    assert d.dehumidifier_on is True, d


def test_saving_switches_off_below_hold():
    d = c.decide(readings(inside_temp=25, inside_rh=66, dehumidifier_on=True), settings())
    assert d.dehumidifier_on is False, d


def test_dew_point_value():
    assert abs(c.dew_point(25, 57) - 15.9) < 0.2
    assert abs(c.dew_point(25, 70) - 19.1) < 0.2


def test_dew_risk_below_rh_max_raises_fan():
    # 25 degC / 66 %: RH under the maximum 70 %, but dew point 18.2 degC > 20 - 2
    d = c.decide(readings(inside_temp=25, inside_rh=66, outside_temp=20, outside_rh=40, inside_co2=900), settings(dew_protection=True))
    assert d.fan_speed == 4 and "Taupunkt" in d.reason, d
    assert d.dehumidifier_on is None  # saving: fan first


def test_dew_risk_outside_wetter_starts_dehumidifier():
    # outside 20 degC / 95 % holds more water than inside 25 degC / 66 %? no: 16.4 vs 15.2 g/m3 -> yes
    d = c.decide(readings(inside_temp=25, inside_rh=66, outside_temp=20, outside_rh=95, inside_co2=900), settings(dew_protection=True))
    assert d.dehumidifier_on is True, d


def test_dew_emergency():
    # dew point 19.6 degC > 20 - 0.5
    d = c.decide(readings(inside_temp=25, inside_rh=72, outside_temp=20, outside_rh=40, inside_co2=900),
                 settings(dew_protection=True, rh_max=80))
    assert d.dehumidifier_on is True and "Taupunkt" in d.reason, d


def test_dew_safe_when_outside_warm():
    d = c.decide(readings(inside_temp=25, inside_rh=66, outside_temp=24, outside_rh=40, inside_co2=900), settings(dew_protection=True))
    assert "Taupunkt" not in d.reason, d


def test_dew_off_keeps_old_behaviour():
    d = c.decide(readings(inside_temp=25, inside_rh=66, outside_temp=20, outside_rh=40, inside_co2=900), settings())
    assert "Taupunkt" not in d.reason, d


def test_phase_defaults_are_consistent():
    # the humidity a VPD target implies must sit below rh_max, but not far below
    for name, ph in c.PHASES.items():
        if name == "drying":
            continue  # no VPD rules while drying
        t = (ph["temp_max"] + ph["temp_min_day"]) / 2
        implied = (c.saturation_vapour_pressure(t - 1.5) - ph["vpd_target"]) / c.saturation_vapour_pressure(t) * 100
        assert ph["rh_max"] - 12 <= implied <= ph["rh_max"] - 3, (name, round(implied, 1))
        assert ph["temp_min_night"] <= ph["temp_min_day"] < ph["temp_max"], name


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print("ok", t.__name__)
    print(len(tests), "tests passed")


# --- v0.3.8: compressor protection, night minimum, emergency mode -----------


def test_dehumidifier_min_run_time():
    # dry enough to stop, but it has only run 5 min
    d = c.decide(readings(inside_rh=50, dehumidifier_on=True, dehumidifier_seconds=300), settings())
    assert d.dehumidifier_on is None and "Mindestlaufzeit" in d.reason
    d = c.decide(readings(inside_rh=50, dehumidifier_on=True, dehumidifier_seconds=c.DEHUM_MIN_ON), settings())
    assert d.dehumidifier_on is False


def test_dehumidifier_pause_also_in_emergency():
    r = readings(inside_rh=80, dehumidifier_on=False, dehumidifier_seconds=120)
    d = c.decide(r, settings())
    assert d.dehumidifier_on is None
    assert "Notfall" in d.reason and "Kompressorpause, an in 4 min" in d.reason
    r.dehumidifier_seconds = c.DEHUM_MIN_OFF
    assert c.decide(r, settings()).dehumidifier_on is True


def test_dehumidifier_unknown_duration_not_blocked():
    d = c.decide(readings(inside_rh=80, dehumidifier_on=False, dehumidifier_seconds=None), settings())
    assert d.dehumidifier_on is True


def test_night_fan_minimum():
    # nothing to do at night: fan goes to the night minimum, not to 0
    r = readings(inside_rh=50, inside_temp=24, light_on=False, fan_speed=2, inside_co2=None)
    assert c.decide(r, settings(fan_min_night=2)).fan_speed is None
    r.fan_speed = 1
    assert c.decide(r, settings(fan_min_night=2)).fan_speed == 2
    # by day the normal minimum applies
    r.light_on, r.fan_speed = True, 2
    assert c.decide(r, settings(fan_min_night=2)).fan_speed == 1
    # brakes (too cold) also stop at the night minimum
    r = readings(inside_temp=15, light_on=False, fan_speed=3, inside_co2=None, outside_temp=10)
    assert c.decide(r, settings(fan_min_night=2)).fan_speed == 2


def test_night_minimum_clamped_to_maximum():
    r = readings(inside_rh=50, light_on=False, fan_speed=3, inside_co2=None)
    assert c.decide(r, settings(fan_min_night=5, fan_max=3)).fan_speed is None


def test_emergency_mode_waits():
    d = c.decide(readings(inside_rh=None, missing_seconds=300), settings())
    assert d.fan_speed is None and d.dehumidifier_on is None
    assert "Notbetrieb ab 10 min" in d.reason


def test_emergency_mode_fan_max_and_cycle():
    s = settings(fan_max=6)
    r = readings(inside_rh=None, inside_temp=None, missing_seconds=c.BLIND_DELAY, fan_speed=2,
                 dehumidifier_on=False, dehumidifier_seconds=None)
    d = c.decide(r, s)
    assert d.fan_speed == 6 and d.dehumidifier_on is True and d.details["emergency_mode"]
    assert d.reason.startswith("Notbetrieb")
    # running for 10 min: keep it on
    r.fan_speed, r.dehumidifier_on, r.dehumidifier_seconds = 6, True, 600
    d = c.decide(r, s)
    assert d.fan_speed is None and d.dehumidifier_on is None
    # 20 min on: off
    r.dehumidifier_seconds = c.BLIND_ON
    assert c.decide(r, s).dehumidifier_on is False
    # off for 20 min: on again
    r.dehumidifier_on, r.dehumidifier_seconds = False, c.BLIND_OFF
    assert c.decide(r, s).dehumidifier_on is True
    r.dehumidifier_seconds = 600
    assert c.decide(r, s).dehumidifier_on is None


def test_emergency_mode_without_fan_or_plug():
    d = c.decide(readings(inside_rh=None, missing_seconds=c.BLIND_DELAY, fan_speed=None, dehumidifier_on=None), settings())
    assert d.fan_speed is None and d.dehumidifier_on is None and "unbekannt" in d.reason


# --- v0.4.0: drying -------------------------------------------------------------


def drying_settings(**kw):
    base = dict(c.PHASES["drying"], fan_min=1, fan_max=6, drying=True, dew_protection=False)
    base.update(kw)
    return c.Settings(**base)


def test_drying_too_humid_dehumidifies_and_vents():
    r = readings(inside_temp=19, inside_rh=66, outside_temp=19, outside_rh=50, light_on=False,
                 fan_speed=2, inside_co2=None, dehumidifier_on=False, dehumidifier_seconds=None)
    d = c.decide(r, drying_settings())
    assert d.fan_speed == 3 and "66 % > 62 %" in d.reason


def test_drying_ignores_vpd_and_co2():
    # 60 % at 19 degC: inside the drying band, nothing to do although the
    # flower VPD rules would call it humid
    r = readings(inside_temp=19, inside_rh=60, outside_temp=19, outside_rh=60, light_on=True,
                 fan_speed=1, inside_co2=400, dehumidifier_on=False)
    d = c.decide(r, drying_settings())
    assert d.fan_speed is None and d.dehumidifier_on is None
    assert "CO2" not in d.reason and "VPD" not in d.reason


def test_drying_floor_stops_dehumidifier_and_fan():
    r = readings(inside_temp=19, inside_rh=52, outside_temp=19, outside_rh=40, light_on=False,
                 fan_speed=3, inside_co2=None, dehumidifier_on=True, dehumidifier_seconds=2000)
    d = c.decide(r, drying_settings())
    assert d.fan_speed == 2 and d.dehumidifier_on is False
    assert "zu trocken für Trocknung" in d.reason


# --- v0.4.7: exhaust after-run, shorter compressor pause ---------------------


def _night(**kw):
    # tent after a dehumidifier cycle at night, room air clearly drier
    base = dict(inside_temp=20.0, inside_rh=66.0, outside_temp=19.0, outside_rh=55.0, light_on=False,
                inside_co2=None, outside_co2=None, fan_speed=2, dehumidifier_on=False, dehumidifier_seconds=60)
    base.update(kw)
    return readings(**base)


def test_compressor_pause_is_six_minutes():
    assert c.DEHUM_MIN_OFF == 360


def test_after_run_jumps_to_fan_max_during_pause():
    d = c.decide(_night(), settings(rh_max=60, fan_max=6, fan_min_night=2))
    assert d.fan_speed == 6  # straight to the maximum, not one step
    assert d.dehumidifier_on is None  # still in the compressor pause
    assert "Abluft-Nachlauf" in d.reason and d.details["after_run"]


def test_after_run_starts_when_switching_off():
    r = _night(inside_rh=55.0, dehumidifier_on=True, dehumidifier_seconds=c.DEHUM_MIN_ON)
    d = c.decide(r, settings(rh_max=60, fan_max=6, fan_min_night=2))
    assert d.dehumidifier_on is False and d.fan_speed == 6
    assert "Abluft-Nachlauf" in d.reason


def test_after_run_holds_at_maximum():
    d = c.decide(_night(fan_speed=6), settings(rh_max=60, fan_max=6, fan_min_night=2))
    assert d.fan_speed is None and "bleibt auf Maximum 6" in d.reason


def test_no_after_run_when_room_not_drier():
    # room air holds as much water as the tent: keep the normal regulation
    r = _night(inside_rh=55.0, outside_temp=20.0, outside_rh=55.0)
    d = c.decide(r, settings(rh_max=60, fan_max=6, fan_min_night=2))
    assert not d.details["after_run"] and "Abluft-Nachlauf" not in d.reason


def test_no_after_run_when_room_values_unknown():
    r = _night(outside_temp=None, outside_rh=None)
    assert not c.decide(r, settings(rh_max=60, fan_max=6)).details["after_run"]


def test_no_after_run_when_too_cold():
    r = _night(inside_temp=16.0, outside_temp=14.0, outside_rh=50.0)
    assert not c.decide(r, settings(rh_max=60, fan_max=6, temp_min_night=16.5)).details["after_run"]


def test_no_after_run_after_the_pause_or_while_drying():
    r = _night(inside_rh=55.0, dehumidifier_seconds=c.DEHUM_MIN_OFF)
    assert not c.decide(r, settings(rh_max=60, fan_max=6)).details["after_run"]
    assert not c.decide(_night(), settings(rh_max=62, fan_max=6, drying=True)).details["after_run"]


# --- v0.4.8: no extra fan wait after an after-run ----------------------------


def test_dehumidifier_restarts_right_after_the_pause_when_after_run_did_not_help():
    # off for 6 min, fan at max for 5 of them (after-run), still too humid
    r = _night(inside_rh=64.0, fan_speed=6, dehumidifier_seconds=c.DEHUM_MIN_OFF, fan_at_max_seconds=c.DEHUM_MIN_OFF - 60)
    d = c.decide(r, settings(rh_max=60, fan_max=6, fan_min_night=2))
    assert d.dehumidifier_on is True and "Nachlauf reicht nicht" in d.reason


def test_still_waits_during_the_pause():
    r = _night(inside_rh=64.0, fan_speed=6, dehumidifier_seconds=c.DEHUM_MIN_OFF - 30, fan_at_max_seconds=c.DEHUM_MIN_OFF - 90)
    assert c.decide(r, settings(rh_max=60, fan_max=6)).dehumidifier_on is None


def test_fan_wait_unchanged_without_after_run():
    # dehumidifier off for an hour, fan only recently at max: the normal 10 min wait applies
    r = _night(inside_rh=64.0, fan_speed=6, dehumidifier_seconds=3600, fan_at_max_seconds=300)
    d = c.decide(r, settings(rh_max=60, fan_max=6))
    assert d.dehumidifier_on is None and "Strom sparen: erst Abluft" in d.reason
