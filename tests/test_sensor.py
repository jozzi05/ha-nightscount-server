"""Sensor entities: every description is wired, units, availability, attributes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("homeassistant")

from custom_components.nightscout.parsers import (
    NightscoutData,
    parse_nightscout_payload,
)
from custom_components.nightscout.sensor import (
    SENSORS,
    NightscoutSensor,
    UnitKind,
)
from tests import payloads as p

TRANSLATIONS = Path(__file__).parents[1] / "custom_components/nightscout/translations/en.json"


def _data(units: str = "mg/dl") -> NightscoutData:
    status = {**p.STATUS, "settings": {**p.STATUS["settings"], "units": units}}
    return parse_nightscout_payload(status, p.ENTRIES, p.DEVICESTATUS, p.PROFILE, p.TREATMENTS, p.NOW)


def _sensors(data: NightscoutData | None) -> dict[str, NightscoutSensor]:
    coordinator: Any = SimpleNamespace(data=data, base_url="https://ns.example")
    entry: Any = SimpleNamespace(unique_id="ns.example", entry_id="entry", title="ns.example")
    return {d.key: NightscoutSensor(coordinator, entry, d) for d in SENSORS}


def test_keys_are_unique() -> None:
    keys = [d.key for d in SENSORS]
    assert len(keys) == len(set(keys)) == 44


def test_every_sensor_has_a_value_on_a_full_payload() -> None:
    """Guards the wiring: a description pointing at the wrong field shows up here."""
    missing = [k for k, s in _sensors(_data()).items() if s.native_value is None]
    assert missing == []


def test_every_sensor_has_a_translation() -> None:
    names = json.loads(TRANSLATIONS.read_text())["entity"]["sensor"]
    assert {d.key for d in SENSORS} == set(names)


def test_unique_ids_keep_the_key_suffix() -> None:
    """The Lovelace card finds entities by ``unique_id`` suffix."""
    for key, sensor in _sensors(_data()).items():
        assert sensor.unique_id == f"ns.example_{key}"


@pytest.mark.parametrize(
    ("units", "glucose_unit", "glucose_prec", "delta_prec"),
    [("mg/dl", "mg/dL", 0, 1), ("mmol", "mmol/L", 1, 2)],
)
def test_units_follow_nightscout_display_unit(
    units: str, glucose_unit: str, glucose_prec: int, delta_prec: int
) -> None:
    sensors = _sensors(_data(units))
    for desc in SENSORS:
        s = sensors[desc.key]
        if desc.unit_kind in (UnitKind.GLUCOSE, UnitKind.DELTA):
            assert s.native_unit_of_measurement == glucose_unit, desc.key
        elif desc.unit_kind == UnitKind.ISF:
            assert s.native_unit_of_measurement == f"{glucose_unit}/U", desc.key
        else:
            assert s.native_unit_of_measurement == desc.native_unit_of_measurement, desc.key
    assert sensors["glucose"].suggested_display_precision == glucose_prec
    assert sensors["eventual_bg"].suggested_display_precision == glucose_prec
    assert sensors["delta"].suggested_display_precision == delta_prec
    assert sensors["iob"].suggested_display_precision == 2


def test_mmol_values_are_converted() -> None:
    sensors = _sensors(_data("mmol"))
    assert sensors["glucose"].native_value == 7.9
    assert sensors["threshold_low"].native_value == 3.1
    assert sensors["profile_isf"].native_value == 2.5


def test_no_data_means_unavailable() -> None:
    for key, sensor in _sensors(None).items():
        assert sensor.available is False, key
        assert sensor.native_value is None, key


def test_missing_value_is_unavailable_except_temp_target() -> None:
    sensors = _sensors(NightscoutData(glucose_unit="mg/dL"))
    available = [k for k, s in sensors.items() if s.available]
    assert available == ["temp_target"]
    assert sensors["temp_target"].native_value is None
    assert sensors["temp_target"].extra_state_attributes == {"active": False}


def test_attributes() -> None:
    sensors = _sensors(_data())
    assert sensors["glucose"].extra_state_attributes == {"direction": "FortyFiveUp", "raw_mgdl": 142.0}
    assert sensors["predicted_min"].extra_state_attributes == {
        "in_minutes": 28,
        "curve": "IOB",
        "horizon_minutes": 60,
        "curves": ["IOB", "UAM"],
    }
    assert sensors["basal_current"].extra_state_attributes == {"temp_basal_active": True, "source": "pump"}
    assert sensors["uploader_battery"].extra_state_attributes == {
        "charging": False,
        "device": "openaps://phone",
        "app": "AAPS",
    }
    assert sensors["temp_target"].extra_state_attributes["reason"] == "Activity"
    assert sensors["last_bolus"].extra_state_attributes["bolus_type"] == "SMB"
    assert sensors["loop_last_run"].extra_state_attributes["algorithm"] == "SMB"
    assert sensors["iob"].extra_state_attributes == {}


def test_reason_is_not_recorded() -> None:
    assert "reason" in NightscoutSensor._unrecorded_attributes
