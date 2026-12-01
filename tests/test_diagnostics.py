"""Diagnostics platform: loaded from diagnostics.py, secret redacted."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.nightscout.const import CONF_API_SECRET, CONF_URL, DOMAIN
from custom_components.nightscout.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.nightscout.parsers import parse_nightscout_payload
from tests import payloads as p


async def test_diagnostics_redacts_secret_and_reports_data() -> None:
    data = parse_nightscout_payload(p.STATUS, p.ENTRIES, [], [], [], p.NOW)
    coordinator = SimpleNamespace(data=data, last_exception=None)
    entry: Any = SimpleNamespace(
        entry_id="e",
        title="ns.example",
        unique_id="ns.example",
        data={CONF_URL: "https://ns.example", CONF_API_SECRET: "s3cret"},
        options={"scan_interval": 60},
    )
    hass: Any = SimpleNamespace(data={DOMAIN: {"e": coordinator}})

    diag = await async_get_config_entry_diagnostics(hass, entry)

    assert diag["entry"]["data"][CONF_API_SECRET] == "** redacted **"
    assert "s3cret" not in repr(diag)
    assert diag["nightscout"] == {
        "version": "15.0.7",
        "glucose_unit": "mg/dL",
        "last_reading_at": p.ago(minutes=2).isoformat(),
    }
    assert diag["last_error"] is None
