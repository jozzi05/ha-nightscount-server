"""Diagnostics for the Nightscout integration.

Home Assistant only loads diagnostics from this ``diagnostics`` platform
module; the function used to live in ``__init__.py`` and was never called.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_API_SECRET, DOMAIN
from .coordinator import NightscoutCoordinator


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator: NightscoutCoordinator | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    data = entry.data.copy()
    if CONF_API_SECRET in data and data.get(CONF_API_SECRET):
        data[CONF_API_SECRET] = "** redacted **"

    diag: dict[str, Any] = {
        "entry": {
            "title": entry.title,
            "unique_id": entry.unique_id,
            "data": data,
            "options": dict(entry.options),
        },
    }

    if coordinator and coordinator.data:
        d = coordinator.data
        diag["nightscout"] = {
            "version": d.nightscout_version,
            "glucose_unit": d.glucose_unit,
            "last_reading_at": d.last_reading_at.isoformat() if d.last_reading_at else None,
        }
    else:
        diag["nightscout"] = None

    if coordinator and coordinator.last_exception:
        diag["last_error"] = repr(coordinator.last_exception)
    else:
        diag["last_error"] = None

    return diag
