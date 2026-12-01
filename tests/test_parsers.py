"""Tests for Nightscout payload parsing."""

from datetime import UTC, datetime

from custom_components.nightscout.parsers import (
    MMOL_CONVERSION,
    latest_sensor_start_from_treatments,
    latest_site_change_from_treatments,
    parse_cannula_timestamp,
    parse_iso_dt,
    parse_nightscout_payload,
)


def test_glucose_mgdl_and_delta_from_two_entries() -> None:
    status = {"settings": {"units": "mg/dl"}, "version": "14.2"}
    d1 = 1_700_000_000_000
    d2 = d1 - 300_000
    entries = [
        {"type": "sgv", "sgv": 120, "date": d1, "delta": 2},
        {"type": "sgv", "sgv": 118, "date": d2},
    ]
    data = parse_nightscout_payload(status, entries, [], [])
    assert data.glucose_unit == "mg/dL"
    assert data.cgm.glucose == 120.0
    assert data.cgm.delta == 2.0
    assert data.cgm.raw_mgdl == 120.0
    assert data.nightscout_version == "14.2"


def test_glucose_mmol_conversion() -> None:
    status = {"settings": {"units": "mmol"}}
    entries = [{"type": "sgv", "sgv": 180, "date": 1_700_000_000_000}]
    data = parse_nightscout_payload(status, entries, [], [])
    assert data.glucose_unit == "mmol/L"
    expected = round(180 / MMOL_CONVERSION, 1)
    assert data.cgm.glucose == expected


def test_iob_cob_from_openaps() -> None:
    status: dict = {}
    now = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
    ds = [
        {
            "date": int(now.timestamp() * 1000) - 60_000,
            "openaps": {"iob": {"iob": 1.25}, "cob": {"cob": 15.0}},
        }
    ]
    data = parse_nightscout_payload(status, [], ds, [], [], now)
    assert data.iob.total == 1.25
    assert data.cob == 15.0


def test_profile_default_from_list() -> None:
    status = {"settings": {}}
    profile = [
        {"mills": 2000, "defaultProfile": "Exercise"},
        {"mills": 1000, "defaultProfile": "Default"},
    ]
    data = parse_nightscout_payload(status, [], [], profile)
    assert data.active_profile == "Exercise"


def test_site_change_from_treatments_picks_latest() -> None:
    older = {"eventType": "Site Change", "mills": 1_700_000_000_000}
    newer = {"eventType": "Site Change", "mills": 1_700_003_600_000}
    dt = latest_site_change_from_treatments([older, newer])
    assert dt == parse_iso_dt(newer["mills"])


def test_cannula_timestamp_does_not_use_bolus_or_status_timestamps() -> None:
    """Regression: pump.status lastbolus updated often — must not drive cannula sensor."""
    ds = {
        "pump": {
            "extended": {},
            "status": {"lastbolus": "2024-06-01T12:00:00+00:00"},
        }
    }
    assert parse_cannula_timestamp(ds) is None


def test_parse_payload_prefers_site_change_treatment_over_devicestatus() -> None:
    status = {"settings": {"units": "mg/dl"}}
    site_ms = 1_700_000_000_000
    treatments = [{"eventType": "Site Change", "mills": site_ms}]
    ds = [
        {
            "date": 999,
            "pump": {
                "extended": {},
                "status": {"lastbolus": "2025-01-01T00:00:00+00:00"},
            },
        }
    ]
    data = parse_nightscout_payload(status, [], ds, [], treatments)
    assert data.treatments.cannula_changed_at == latest_site_change_from_treatments(treatments)


def test_last_reading_timestamp() -> None:
    status = {"settings": {"units": "mg/dl"}}
    ts = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
    ms = int(ts.timestamp() * 1000)
    entries = [{"type": "sgv", "sgv": 100, "date": ms}]
    data = parse_nightscout_payload(status, entries, [], [])
    assert data.cgm.last_reading_at == ts


def test_sensor_start_from_treatments_picks_latest_start_or_change() -> None:
    start = {"eventType": "Sensor Start", "created_at": "2024-01-01T08:00:00.000Z"}
    change = {"eventType": "Sensor Change", "created_at": "2024-01-05T08:00:00Z"}
    other = {"eventType": "Site Change", "created_at": "2024-01-06T08:00:00Z"}
    dt = latest_sensor_start_from_treatments([start, change, other])
    assert dt == datetime(2024, 1, 5, 8, 0, 0, tzinfo=UTC)


def test_treatment_timestamps_without_devicestatus() -> None:
    """Regression: cannula/sensor stayed unavailable when only treatments had the data."""
    status = {"settings": {"units": "mg/dl"}}
    treatments = [
        {"eventType": "Site Change", "created_at": "2024-01-03T10:00:00Z"},
        {"eventType": "Sensor Start", "created_at": "2024-01-01T09:30:00Z"},
    ]
    data = parse_nightscout_payload(status, [], [], [], treatments)
    assert data.treatments.cannula_changed_at == datetime(2024, 1, 3, 10, 0, 0, tzinfo=UTC)
    assert data.treatments.sensor_started_at == datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC)
