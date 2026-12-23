"""Apply a light target to a controller port, with the dark period guard.

Used by the set_schedule action and by the light entities of a regulation.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.util import dt as dt_util

from .connection import ACInfinityConnection
from .light_logic import Target, switch_now_problem
from .protocol import WRITABLE_MODES

_LOGGER = logging.getLogger(__name__)


class LightGuardError(Exception):
    """Writing now would switch the light at once."""


def now_minutes() -> int:
    now = dt_util.now()
    return now.hour * 60 + now.minute


def current_target(state: dict[str, Any]) -> Target | None:
    mode = state.get("mode")
    if mode == "on":
        return Target("on")
    if mode == "off":
        return Target("off")
    if mode == "schedule" and state.get("on") is not None and state.get("off") is not None:
        return Target("schedule", state["on"], state["off"])
    return None


async def async_apply(connection: ACInfinityConnection, port: int, target: Target, force: bool = False) -> dict[str, Any]:
    """Read the port, check the guard, write times and mode, return what happened."""
    state = await connection.async_read_light(port)
    current = current_target(state)
    problem = switch_now_problem(current, target, now_minutes())
    if problem and not force:
        raise LightGuardError(f"Nicht übertragen: {problem}. Zu einer Zeit ändern, in der sich am Licht nichts ändert, oder erzwingen.")
    result: dict[str, Any] = {"before": state, "target": target.describe(), "forced": bool(problem and force)}
    if target.mode == "schedule":
        if (state.get("on"), state.get("off")) != (target.on, target.off):
            result["schedule"] = await connection.async_set_schedule(port, target.on, target.off)
            if not result["schedule"]["success"]:
                raise RuntimeError(f"Zeitplan nicht übernommen: {result['schedule']}")
        else:
            result["schedule"] = "unverändert"
    if state.get("mode") != target.mode:
        result["mode"] = await connection.async_set_port_mode(port, WRITABLE_MODES[target.mode])
        if not result["mode"]["success"]:
            raise RuntimeError(f"Modus nicht übernommen: {result['mode']}")
    else:
        result["mode"] = "unverändert"
    result["after"] = await connection.async_read_light(port)
    _LOGGER.info("Light applied on port %s: %s", port, result)
    return result
