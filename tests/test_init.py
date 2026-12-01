"""Full setup in a test Home Assistant: entity ids, names and defaults."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    mock_integration,
)

from custom_components.nightscout.const import CONF_URL, DOMAIN
from custom_components.nightscout.parsers import parse_nightscout_payload
from custom_components.nightscout.sensor import SENSORS
from tests import payloads as p

DISABLED_BY_DEFAULT = {
    "cgm_device",
    "profile_dia",
    "pump_status",
    "threshold_low",
    "threshold_target_low",
    "threshold_target_high",
    "threshold_high",
}


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/nightscout."""


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    # The card's frontend dependencies are not under test here.
    for dependency in ("http", "frontend", "lovelace"):
        mock_integration(hass, MockModule(dependency))
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="ns.example.com",
        unique_id="ns.example.com",
        data={CONF_URL: "https://ns.example.com"},
    )
    entry.add_to_hass(hass)
    data = parse_nightscout_payload(
        p.STATUS, p.ENTRIES, p.DEVICESTATUS, p.PROFILE, p.TREATMENTS, p.NOW
    )
    with (
        patch("custom_components.nightscout._async_register_frontend", AsyncMock()),
        patch(
            "custom_components.nightscout.coordinator.NightscoutCoordinator._async_update_data",
            AsyncMock(return_value=data),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_entity_ids_are_short_and_stable(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    registry = er.async_get(hass)
    ids = {
        e.unique_id.removeprefix("ns.example.com_"): e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert ids == {d.key: f"sensor.ns_example_com_{d.key}" for d in SENSORS}


async def test_friendly_names_come_from_translations(hass: HomeAssistant) -> None:
    await _setup(hass)
    iob = hass.states.get("sensor.ns_example_com_iob")
    assert iob is not None
    assert iob.attributes["friendly_name"] == "ns.example.com Insulin on board (total)"
    assert iob.state == "2.31"


async def test_rarely_needed_sensors_are_disabled_by_default(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    registry = er.async_get(hass)
    disabled = {
        e.unique_id.removeprefix("ns.example.com_")
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        if e.disabled_by is not None
    }
    assert disabled == DISABLED_BY_DEFAULT


async def test_options_form_offers_both_intervals(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    with patch("custom_components.nightscout.async_setup_entry", AsyncMock(return_value=True)):
        flow = await hass.config_entries.options.async_init(entry.entry_id)
        schema = flow["data_schema"].schema
        assert {str(k) for k in schema} == {"scan_interval", "details_interval"}
        defaults = {str(k): k.default() for k in schema}
        assert defaults == {"scan_interval": 60, "details_interval": 10}

        result = await hass.config_entries.options.async_configure(
            flow["flow_id"], {"scan_interval": 120, "details_interval": 3}
        )
    assert result["type"] == "create_entry"
    assert entry.options == {"scan_interval": 120, "details_interval": 3}


async def test_details_interval_is_validated(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(Exception, match="details_interval"):
        await hass.config_entries.options.async_configure(
            flow["flow_id"], {"scan_interval": 60, "details_interval": 0}
        )
