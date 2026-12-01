"""Tests for Nightscout payload parsing (basic shapes; fixed clock)."""

from datetime import UTC, datetime, timedelta

from custom_components.nightscout.parsers import (
    MMOL_CONVERSION,
    latest_sensor_start_from_treatments,
    latest_site_change_from_treatments,
    parse_cannula_timestamp,
    parse_nightscout_payload,
)

NOW = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def test_glucose_mgdl_and_uploader_delta() -> None:
    status = {"settings": {"units": "mg/dl"}, "version": "14.2"}
    entries = [
        {"type": "sgv", "sgv": 120, "date": _ms(NOW - timedelta(minutes=1)), "delta": 2},
        {"type": "sgv", "sgv": 118, "date": _ms(NOW - timedelta(minutes=6))},
    ]
    data = parse_nightscout_payload(status, entries, [], [], [], NOW)
    assert data.glucose_unit == "mg/dL"
    assert data.cgm.glucose == 120.0
    assert data.cgm.delta == 2.0  # the uploader's own delta wins
    assert data.cgm.raw_mgdl == 120.0
    assert data.nightscout_version == "14.2"


def test_glucose_mmol_conversion() -> None:
    status = {"settings": {"units": "mmol"}}
    entries = [{"type": "sgv", "sgv": 180, "date": _ms(NOW)}]
    data = parse_nightscout_payload(status, entries, [], [], [], NOW)
    assert data.glucose_unit == "mmol/L"
    assert data.cgm.glucose == round(180 / MMOL_CONVERSION, 1) == 10.0


def test_iob_cob_from_openaps() -> None:
    ds = [
        {
            "date": _ms(NOW - timedelta(minutes=1)),
            "openaps": {"iob": {"iob": 1.25}, "cob": {"cob": 15.0}},
        }
    ]
    data = parse_nightscout_payload({}, [], ds, [], [], NOW)
    assert data.iob.total == 1.25
    assert data.cob == 15.0


def test_profile_default_from_newest_document() -> None:
    profile = [
        {"mills": 2000, "defaultProfile": "Exercise"},
        {"mills": 1000, "defaultProfile": "Default"},
    ]
    data = parse_nightscout_payload({"settings": {}}, [], [], profile, [], NOW)
    assert data.active_profile == "Exercise"


def test_site_change_from_treatments_picks_latest() -> None:
    older = {"eventType": "Site Change", "mills": 1_700_000_000_000}
    newer = {"eventType": "Site Change", "mills": 1_700_003_600_000}
    assert latest_site_change_from_treatments([older, newer]) == datetime(
        2023, 11, 14, 23, 13, 20, tzinfo=UTC
    )


def test_cannula_timestamp_does_not_use_bolus_or_status_timestamps() -> None:
    """Regression: pump.status lastbolus updated often — must not drive cannula sensor."""
    ds = {"pump": {"extended": {}, "status": {"lastbolus": "2024-06-01T12:00:00+00:00"}}}
    assert parse_cannula_timestamp(ds) is None


def test_site_change_treatment_wins_over_devicestatus() -> None:
    site_at = NOW - timedelta(days=2)
    treatments = [{"eventType": "Site Change", "mills": _ms(site_at)}]
    ds = [
        {
            "date": _ms(NOW),
            "pump": {
                "clock": NOW.isoformat(),
                "extended": {"cannulaAge": 60},  # would say 1 hour ago
                "status": {"lastbolus": "2025-01-01T00:00:00+00:00"},
            },
        }
    ]
    data = parse_nightscout_payload({}, [], ds, [], treatments, NOW)
    assert data.treatments.cannula_changed_at == site_at


def test_cannula_from_pump_age_when_no_treatment() -> None:
    ds = [{"date": _ms(NOW), "pump": {"clock": NOW.isoformat(), "extended": {"cannulaAge": 60}}}]
    data = parse_nightscout_payload({}, [], ds, [], [], NOW)
    assert data.treatments.cannula_changed_at == NOW - timedelta(hours=1)


def test_last_reading_timestamp() -> None:
    entries = [{"type": "sgv", "sgv": 100, "date": _ms(NOW)}]
    data = parse_nightscout_payload({}, entries, [], [], [], NOW)
    assert data.cgm.last_reading_at == NOW


def test_sensor_start_from_treatments_picks_latest_start_or_change() -> None:
    start = {"eventType": "Sensor Start", "created_at": "2024-01-01T08:00:00.000Z"}
    change = {"eventType": "Sensor Change", "created_at": "2024-01-05T08:00:00Z"}
    other = {"eventType": "Site Change", "created_at": "2024-01-06T08:00:00Z"}
    dt = latest_sensor_start_from_treatments([start, change, other])
    assert dt == datetime(2024, 1, 5, 8, 0, 0, tzinfo=UTC)


def test_treatment_timestamps_without_devicestatus() -> None:
    """Regression: cannula/sensor stayed unavailable when only treatments had the data."""
    treatments = [
        {"eventType": "Site Change", "created_at": "2024-01-03T10:00:00Z"},
        {"eventType": "Sensor Start", "created_at": "2024-01-01T09:30:00Z"},
    ]
    data = parse_nightscout_payload({}, [], [], [], treatments, NOW)
    assert data.treatments.cannula_changed_at == datetime(2024, 1, 3, 10, 0, 0, tzinfo=UTC)
    assert data.treatments.sensor_started_at == datetime(2024, 1, 1, 9, 30, 0, tzinfo=UTC)
