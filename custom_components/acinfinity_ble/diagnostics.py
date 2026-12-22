"""Diagnostics download: raw advertisement and status data without the MAC address."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.core import HomeAssistant

from . import ACInfinityConfigEntry, ACInfinityData


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ACInfinityConfigEntry) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    data = entry.runtime_data
    if not isinstance(data, ACInfinityData):
        return {"kind": "regulation", "options": dict(entry.options or entry.data)}
    c = data.connection
    return {
        "kind": "controller",
        "connected": c.connected,
        "keep_connected": c.keep_connected,
        "port_count": c.port_count,
        "advertisement_raw": c.adv_raw,
        "status_raw": c.status_raw,
        "status": dict(c.status),
        "status_age_s": round(time.monotonic() - c.status_time, 1) if c.status_time else None,
    }
