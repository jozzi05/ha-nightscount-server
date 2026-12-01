"""Diagnostics platform: loaded from diagnostics.py, URL and secret redacted."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.nightscout.const import CONF_API_SECRET, CONF_URL, DOMAIN
from custom_components.nightscout.diagnostics import async_get_config_entry_diagnostics
from custom_components.nightscout.parsers import parse_nightscout_payload
from tests import payloads as p

REDACTED = "**REDACTED**"


async def test_diagnostics_redact_url_and_secret_and_report_state() -> None:
    data = parse_nightscout_payload(
        p.STATUS, p.ENTRIES, p.DEVICESTATUS, p.PROFILE, p.TREATMENTS, p.NOW
    )
    coordinator = SimpleNamespace(data=data, diagnostics=lambda: {"last_update_success": True})
    entry: Any = SimpleNamespace(
        entry_id="e",
        title="my-ns.example.com",
        unique_id="my-ns.example.com",
        data={CONF_URL: "https://my-ns.example.com", CONF_API_SECRET: "s3cret"},
        options={"scan_interval": 60},
    )
    hass: Any = SimpleNamespace(data={DOMAIN: {"e": coordinator}})

    diag = await async_get_config_entry_diagnostics(hass, entry)

    assert "s3cret" not in repr(diag)
    assert "my-ns.example.com" not in repr(diag)  # the URL alone can open the glucose data
    assert diag["entry"] == {
        "title": REDACTED,
        "unique_id": REDACTED,
        "data": {CONF_URL: REDACTED, CONF_API_SECRET: REDACTED},
        "options": {"scan_interval": 60},
    }
    assert diag["coordinator"] == {"last_update_success": True}
    assert diag["nightscout"] == {
        "version": "15.0.7",
        "glucose_unit": "mg/dL",
        "last_reading_at": p.ago(minutes=2).isoformat(),
        "cgm_stale": False,
        "loop_stale": False,
        "loop_last_run": p.ago(minutes=2).isoformat(),
        "has_loop": True,
        "has_pump": True,
        "profile_switch_active": False,
    }


async def test_diagnostics_without_data() -> None:
    entry: Any = SimpleNamespace(entry_id="e", title="t", unique_id="u", data={}, options={})
    diag = await async_get_config_entry_diagnostics(SimpleNamespace(data={}), entry)  # type: ignore[arg-type]
    assert (diag["coordinator"], diag["nightscout"]) == (None, None)
