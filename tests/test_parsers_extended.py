"""Tests for the extended (loop, basal, profile, treatment) parsing."""

from datetime import datetime, timedelta, timezone

from custom_components.nightscout.parsers import (
    MMOL_CONVERSION,
    parse_iob_parts,
    parse_nightscout_payload,
    profile_now,
)

UTC = timezone.utc
NOW = datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _oref_row(**suggested) -> dict:
    base = {
        "timestamp": _iso(NOW - timedelta(minutes=2)),
        "eventualBG": 150,
        "targetBG": 100,
        "insulinReq": 0.5,
        "sensitivityRatio": 1.1,
        "variable_sens": 40,
        "reason": "test reason",
        "algorithm": "SMB",
        "predBGs": {
            "IOB": [120, 110, 100, 95, 98],
            "UAM": [120, 125, 130],
            "ZT": [120, 60, 40],
        },
    }
    base.update(suggested)
    return {
        "created_at": _iso(NOW - timedelta(minutes=1)),
        "uploaderBattery": 55,
        "isCharging": True,
        "device": "openaps://phone",
        "openaps": {"suggested": base, "iob": {"iob": 2.5, "basaliob": -0.4}},
        "pump": {"reservoir": 80, "status": {"status": "Closed loop"}},
    }


def test_iob_split_total_bolus_basal() -> None:
    total, bolus, basal = parse_iob_parts({"iob": {"iob": 2.5, "basaliob": -0.4}}, None)
    assert total == 2.5
    assert basal == -0.4
    assert bolus == 2.9  # boluses minus the insulin a low temp withheld


def test_iob_loop_total_only() -> None:
    assert parse_iob_parts(None, {"iob": {"iob": 1.2}}) == (1.2, None, None)


def test_uploader_battery_is_not_pump_battery() -> None:
    data = parse_nightscout_payload({}, [], [_oref_row()], [], [], NOW)
    assert data.pump_battery_percent is None
    assert data.values["uploader_battery"] == 55
    assert data.attributes["uploader_battery"]["charging"] is True


def test_loop_values_and_prediction_ignore_zero_temp_curve() -> None:
    data = parse_nightscout_payload({}, [], [_oref_row()], [], [], NOW)
    v = data.values
    assert v["iob_bolus"] == 2.9 and v["iob_basal"] == -0.4
    assert v["eventual_bg"] == 150
    assert v["predicted_min"] == 95  # IOB curve at +15 min, ZT 40 ignored
    assert data.attributes["predicted_min"]["in_minutes"] == 15
    assert data.attributes["predicted_min"]["curve"] == "IOB"
    assert v["predicted_max"] == 130
    assert v["algorithm_isf"] == 40
    assert v["pump_status"] == "Closed loop"
    assert v["loop_last_run"] == NOW - timedelta(minutes=2)
    assert data.attributes["loop_last_run"]["reason"] == "test reason"


def test_mmol_display_converts_glucose_values() -> None:
    status = {"settings": {"units": "mmol", "thresholds": {"bgLow": 54, "bgHigh": 180}}}
    data = parse_nightscout_payload(status, [], [_oref_row()], [], [], NOW)
    assert data.values["eventual_bg"] == round(150 / MMOL_CONVERSION, 1)
    assert data.values["threshold_low"] == round(54 / MMOL_CONVERSION, 1)
    assert data.values["threshold_high"] == round(180 / MMOL_CONVERSION, 1)


def test_loop_app_devicestatus() -> None:
    row = {
        "created_at": _iso(NOW),
        "loop": {
            "timestamp": _iso(NOW - timedelta(minutes=1)),
            "iob": {"iob": 1.5},
            "cob": {"cob": 12},
            "predicted": {"values": [110, 105, 100, 102, 120]},
            "enacted": {"rate": 0.0, "duration": 30, "timestamp": _iso(NOW - timedelta(minutes=10))},
        },
        "uploader": {"battery": 80},
    }
    data = parse_nightscout_payload({}, [], [row], [], [], NOW)
    assert data.iob == 1.5 and data.cob == 12
    assert data.values["eventual_bg"] == 120
    assert data.values["predicted_min"] == 100
    assert data.values["basal_current"] == 0.0
    assert data.values["temp_basal_remaining"] == 20
    assert data.values["uploader_battery"] == 80


def test_newest_row_per_kind_when_uploaders_interleave() -> None:
    loop_row = _oref_row()
    xdrip_row = {"created_at": _iso(NOW), "uploaderBattery": 30, "device": "xDrip"}
    data = parse_nightscout_payload({}, [], [loop_row, xdrip_row], [], [], NOW)
    assert data.iob == 2.5  # not lost because a newer row has no openaps
    assert data.values["uploader_battery"] == 30


PROFILE = [
    {
        "mills": 1,
        "defaultProfile": "Main",
        "store": {
            "Main": {
                "timezone": "Europe/Warsaw",
                "units": "mmol",
                "dia": 5,
                "basal": [
                    {"time": "00:00", "timeAsSeconds": 0, "value": 0.7},
                    {"time": "12:00", "timeAsSeconds": 43200, "value": 0.9},
                    {"time": "14:00", "timeAsSeconds": 50400, "value": 0.5},
                ],
                "sens": [{"time": "00:00", "value": 2.5}],
                "carbratio": [{"time": "00:00", "value": 10}],
                "target_low": [{"time": "00:00", "value": 5.5}],
                "target_high": [{"time": "00:00", "value": 6}],
            }
        },
    }
]


def test_profile_schedule_uses_profile_timezone() -> None:
    # 12:00 UTC = 13:00 in Warsaw (winter) -> 12:00 slot
    assert profile_now(PROFILE, NOW)["basal"] == 0.9
    assert profile_now(PROFILE, NOW - timedelta(hours=2))["basal"] == 0.7


def test_profile_values_converted_to_display_unit() -> None:
    status = {"settings": {"units": "mg/dl"}}
    data = parse_nightscout_payload(status, [], [], PROFILE, [], NOW)
    assert data.values["profile_isf"] == round(2.5 * MMOL_CONVERSION, 0)
    assert data.values["profile_target_low"] == round(5.5 * MMOL_CONVERSION, 0)
    assert data.values["profile_carb_ratio"] == 10
    assert data.values["basal_scheduled"] == 0.9
    assert data.values["basal_current"] == 0.9


def test_temp_target_active_and_expired() -> None:
    tt = {
        "eventType": "Temporary Target",
        "created_at": _iso(NOW - timedelta(minutes=10)),
        "duration": 60,
        "targetBottom": 140,
        "targetTop": 140,
        "reason": "Activity",
        "units": "mg/dl",
    }
    data = parse_nightscout_payload({}, [], [], [], [tt], NOW)
    assert data.values["temp_target"] == 140
    assert data.attributes["temp_target"]["reason"] == "Activity"
    later = parse_nightscout_payload({}, [], [], [], [tt], NOW + timedelta(hours=1))
    assert later.values["temp_target"] is None
    assert later.attributes["temp_target"] == {"active": False}


def test_temp_target_cancel_has_zero_duration() -> None:
    tt = {"eventType": "Temporary Target", "created_at": _iso(NOW), "duration": 0, "targetBottom": 140}
    data = parse_nightscout_payload({}, [], [], [], [tt], NOW)
    assert data.values["temp_target"] is None


def test_treatment_derived_values() -> None:
    treatments = [
        {"eventType": "Correction Bolus", "insulin": 0.4, "type": "SMB", "date": int((NOW - timedelta(minutes=5)).timestamp() * 1000)},
        {"eventType": "Meal Bolus", "insulin": 4, "carbs": 40, "created_at": _iso(NOW - timedelta(hours=1))},
        {"eventType": "Insulin Change", "created_at": _iso(NOW - timedelta(days=2))},
        {"eventType": "Pump Battery Change", "created_at": _iso(NOW - timedelta(days=9))},
        {"eventType": "Announcement", "notes": "Hello", "created_at": _iso(NOW - timedelta(hours=3))},
        {"eventType": "Temp Basal", "absolute": 1.2, "duration": 30, "created_at": _iso(NOW - timedelta(minutes=5))},
    ]
    data = parse_nightscout_payload({}, [], [], [], treatments, NOW)
    v = data.values
    assert v["last_bolus"] == 0.4
    assert data.attributes["last_bolus"]["bolus_type"] == "SMB"
    assert v["last_carbs"] == 40
    assert v["last_carbs_at"] == NOW - timedelta(hours=1)
    assert v["insulin_changed"] == NOW - timedelta(days=2)
    assert v["pump_battery_changed"] == NOW - timedelta(days=9)
    assert v["last_announcement"] == "Hello"
    assert v["basal_current"] == 1.2
    assert v["temp_basal_remaining"] == 25


def test_trend_and_cgm_device() -> None:
    entries = [{"type": "sgv", "sgv": 100, "date": 1_700_000_000_000, "direction": "Flat", "device": "Some CGM"}]
    data = parse_nightscout_payload({}, entries, [], [], [], NOW)
    assert data.values["trend"] == "Flat"
    assert data.values["cgm_device"] == "Some CGM"
