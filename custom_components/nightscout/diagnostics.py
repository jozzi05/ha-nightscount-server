"""Diagnostics for the Nightscout integration.

Home Assistant only loads diagnostics from this ``diagnostics`` platform module.
The Nightscout URL is redacted along with the secret: on most sites the URL
alone gives read access to the glucose history, and diagnostics files are
often pasted into public issues.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_API_SECRET, CONF_URL, DOMAIN
from .coordinator import NightscoutCoordinator

TO_REDACT = {CONF_API_SECRET, CONF_URL, "title", "unique_id"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator: NightscoutCoordinator | None = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    diag: dict[str, Any] = {
        "entry": async_redact_data(
            {
                "title": entry.title,
                "unique_id": entry.unique_id,
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            TO_REDACT,
        ),
        "coordinator": coordinator.diagnostics() if coordinator else None,
        "nightscout": None,
    }
    if coordinator and coordinator.data:
        d = coordinator.data
        diag["nightscout"] = {
            "version": d.nightscout_version,
            "glucose_unit": d.glucose_unit,
            "last_reading_at": d.last_reading_at.isoformat() if d.last_reading_at else None,
            "cgm_stale": d.cgm.stale,
            "loop_stale": d.loop.stale,
            "loop_last_run": d.loop.last_run.isoformat() if d.loop.last_run else None,
            "has_loop": d.iob.total is not None,
            "has_pump": d.devices.reservoir is not None or d.basal.temp_active is not None,
            "profile_switch_active": d.profile.percentage is not None,
        }
    return diag
