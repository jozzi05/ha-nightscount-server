"""Regression tests for malformed data and uploader-specific shapes."""

from __future__ import annotations

from datetime import timedelta

import pytest

from custom_components.nightscout.parsers import (
    CHANGE_EVENT_TYPES,
    parse_iso_dt,
    parse_nightscout_payload,
    parse_pump_battery_percent,
    parse_reservoir,
    prediction_summary,
    schedule_value,
    temp_basal_now,
)
from tests.payloads import NOW, ago, iso


@pytest.mark.parametrize("value", [1e30, -1e30, float("nan"), float("inf"), True, "garbage"])
def test_bad_timestamps_do_not_raise(value: object) -> None:
    assert parse_iso_dt(value) is None


def test_bad_timestamp_in_one_treatment_does_not_fail_update() -> None:
    treatments = [
        {"eventType": "Site Change", "date": 1e30},
        {"eventType": "Site Change", "created_at": iso(ago(days=1))},
    ]
    data = parse_nightscout_payload({}, [], [], [], treatments, NOW)
    assert data.treatments.cannula_changed_at == ago(days=1)


@pytest.mark.parametrize("value", ["nan", "inf", float("nan")])
def test_non_finite_numbers_are_ignored(value: object) -> None:
    ds = [{"created_at": iso(NOW), "uploaderBattery": value}]
    assert parse_nightscout_payload({}, [], ds, [], [], NOW).devices.uploader_battery is None


def test_zero_is_a_value_not_missing() -> None:
    assert parse_pump_battery_percent({"pump": {"batteryPercent": 0}}) == 0
    assert parse_reservoir({"pump": {"extended": {"reservoir": 0}}}) == 0


def test_openaps_iob_as_list() -> None:
    """oref0 rigs post ``openaps.iob`` as a list of ticks; the first is now."""
    ds = [
        {
            "created_at": iso(NOW),
            "openaps": {"iob": [{"iob": 1.7, "basaliob": 0.2}, {"iob": 1.5, "basaliob": 0.1}]},
        }
    ]
    iob = parse_nightscout_payload({}, [], ds, [], [], NOW).iob
    assert (iob.total, iob.basal, iob.bolus) == (1.7, 0.2, 1.5)


def test_malformed_profile_documents_are_skipped() -> None:
    profile = [
        "junk",
        {"mills": "bad"},
        {"mills": 5, "defaultProfile": "P", "store": {"P": {"dia": 4}}},
    ]
    data = parse_nightscout_payload({}, [], [], profile, [], NOW)
    assert data.active_profile == "P"
    assert data.profile.dia == 4


def test_schedule_wraps_before_first_slot() -> None:
    schedule = [{"time": "06:00", "value": 1.0}, {"time": "22:00", "value": 0.5}]
    assert schedule_value(schedule, 3 * 3600) == 0.5  # 03:00 -> yesterday's 22:00 slot
    assert schedule_value(schedule, 7 * 3600) == 1.0


def test_change_events_match_query_exactly() -> None:
    """The coordinator queries CHANGE_EVENT_TYPES; the parser must accept each one."""
    for event_type in CHANGE_EVENT_TYPES:
        data = parse_nightscout_payload(
            {}, [], [], [], [{"eventType": event_type, "created_at": iso(NOW)}], NOW
        )
        t = data.treatments
        found = [
            t.cannula_changed_at,
            t.sensor_started_at,
            t.insulin_changed_at,
            t.pump_battery_changed_at,
        ]
        assert NOW in found, event_type


def test_prediction_minutes_follow_list_position_with_gaps() -> None:
    openaps = {"suggested": {"timestamp": iso(NOW), "predBGs": {"IOB": [120, None, 90, 100]}}}
    pred = prediction_summary(openaps, None)
    assert pred is not None
    assert (pred.low, pred.low_in_minutes) == (90, 10)  # third point = +10 min


def test_temp_basal_pump_remaining_is_aged_from_pump_clock() -> None:
    pump = {
        "clock": iso(ago(minutes=4)),
        "extended": {"BaseBasalRate": 1, "TempBasalAbsoluteRate": 2, "TempBasalRemaining": 10},
    }
    temp = temp_basal_now(pump, None, None, [], NOW)
    assert temp is not None and (temp.rate, temp.remaining) == (2, 6)


def test_temp_basal_pump_expired_since_upload() -> None:
    pump = {
        "clock": iso(ago(minutes=15)),
        "extended": {"BaseBasalRate": 1, "TempBasalAbsoluteRate": 2, "TempBasalRemaining": 10},
    }
    temp = temp_basal_now(pump, None, None, [], NOW)
    assert temp is not None and temp.rate is None and temp.remaining == 0


def test_temp_basal_skips_unusable_and_unreceived_candidates() -> None:
    treatments = [
        {"eventType": "Temp Basal", "created_at": iso(ago(minutes=1)), "duration": 30}
    ]  # no rate
    loop_unreceived = {
        "enacted": {
            "rate": 0.0,
            "duration": 30,
            "timestamp": iso(ago(minutes=2)),
            "received": False,
        }
    }
    openaps = {"enacted": {"rate": 1.4, "duration": 30, "timestamp": iso(ago(minutes=5))}}
    temp = temp_basal_now(None, openaps, loop_unreceived, treatments, NOW)
    assert temp is not None and (temp.rate, temp.remaining, temp.source) == (1.4, 25, "loop")


def test_temp_basal_expired_treatment_means_no_temp() -> None:
    treatments = [
        {
            "eventType": "Temp Basal",
            "created_at": iso(NOW - timedelta(hours=1)),
            "absolute": 2,
            "duration": 30,
        }
    ]
    temp = temp_basal_now(None, None, None, treatments, NOW)
    assert temp is not None and temp.rate is None and temp.remaining == 0
