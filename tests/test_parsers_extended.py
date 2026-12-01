"""Tests for the extended (loop, basal, profile, treatment) parsing."""

from datetime import UTC, datetime, timedelta

from custom_components.nightscout.parsers import (
    MMOL_CONVERSION,
    build_profile,
    parse_iob_parts,
    parse_nightscout_payload,
)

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
    iob = parse_iob_parts({"iob": {"iob": 2.5, "basaliob": -0.4}}, None)
    assert iob.total == 2.5
    assert iob.basal == -0.4
    assert iob.bolus == 2.9  # boluses minus the insulin a low temp withheld


def test_iob_loop_total_only() -> None:
    iob = parse_iob_parts(None, {"iob": {"iob": 1.2}})
    assert (iob.total, iob.bolus, iob.basal) == (1.2, None, None)


def test_uploader_battery_is_not_pump_battery() -> None:
    data = parse_nightscout_payload({}, [], [_oref_row()], [], [], NOW)
    assert data.devices.pump_battery is None
    assert data.devices.uploader_battery == 55
    assert data.devices.uploader_charging is True


def test_loop_values_and_prediction_ignore_zero_temp_curve() -> None:
    data = parse_nightscout_payload({}, [], [_oref_row()], [], [], NOW)
    assert data.iob.bolus == 2.9 and data.iob.basal == -0.4
    loop = data.loop
    assert loop.eventual_bg == 150
    assert loop.predicted_low == 95  # IOB curve, ZT 40 ignored
    assert loop.prediction is not None
    assert loop.prediction.low_in_minutes == 13  # +15 min after a forecast made 2 min ago
    assert loop.prediction.low_curve == "IOB"
    assert loop.predicted_high == 130
    assert loop.isf == 40
    assert data.devices.pump_status == "Closed loop"
    assert loop.last_run == NOW - timedelta(minutes=2)
    assert loop.reason == "test reason"


def test_mmol_display_converts_glucose_values() -> None:
    status = {"settings": {"units": "mmol", "thresholds": {"bgLow": 54, "bgHigh": 180}}}
    data = parse_nightscout_payload(status, [], [_oref_row()], [], [], NOW)
    assert data.loop.eventual_bg == round(150 / MMOL_CONVERSION, 1)
    assert data.thresholds.low == round(54 / MMOL_CONVERSION, 1)
    assert data.thresholds.high == round(180 / MMOL_CONVERSION, 1)


def test_loop_app_devicestatus() -> None:
    row = {
        "created_at": _iso(NOW),
        "loop": {
            "timestamp": _iso(NOW - timedelta(minutes=1)),
            "iob": {"iob": 1.5},
            "cob": {"cob": 12},
            "predicted": {"values": [110, 105, 100, 102, 120]},
            "enacted": {
                "rate": 0.0,
                "duration": 30,
                "timestamp": _iso(NOW - timedelta(minutes=10)),
            },
        },
        "uploader": {"battery": 80},
    }
    data = parse_nightscout_payload({}, [], [row], [], [], NOW)
    assert data.iob.total == 1.5 and data.cob == 12
    assert data.loop.eventual_bg == 120
    assert data.loop.predicted_low == 100
    assert data.basal.current == 0.0
    assert data.basal.temp_remaining == 20
    assert data.devices.uploader_battery == 80


def test_newest_row_per_kind_when_uploaders_interleave() -> None:
    loop_row = _oref_row()
    xdrip_row = {"created_at": _iso(NOW), "uploaderBattery": 30, "device": "xDrip"}
    data = parse_nightscout_payload({}, [], [loop_row, xdrip_row], [], [], NOW)
    assert data.iob.total == 2.5  # not lost because a newer row has no openaps
    assert data.devices.uploader_battery == 55  # the loop phone, not the newer xDrip+ row


def test_uploader_battery_falls_back_to_any_phone() -> None:
    loop_row = _oref_row()
    del loop_row["uploaderBattery"]
    xdrip_row = {"created_at": _iso(NOW), "uploaderBattery": 30, "device": "xDrip"}
    data = parse_nightscout_payload({}, [], [loop_row, xdrip_row], [], [], NOW)
    assert data.devices.uploader_battery == 30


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
    assert build_profile(PROFILE, NOW, mmol=True).basal == 0.9
    assert build_profile(PROFILE, NOW - timedelta(hours=2), mmol=True).basal == 0.7


def test_profile_values_converted_to_display_unit() -> None:
    status = {"settings": {"units": "mg/dl"}}
    data = parse_nightscout_payload(status, [], [], PROFILE, [], NOW)
    assert data.profile.isf == round(2.5 * MMOL_CONVERSION, 0)
    assert data.profile.target_low == round(5.5 * MMOL_CONVERSION, 0)
    assert data.profile.carb_ratio == 10
    assert data.basal.scheduled == 0.9
    assert data.basal.current == 0.9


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
    tt_now = data.treatments.temp_target
    assert tt_now is not None and tt_now.value == 140
    assert tt_now.reason == "Activity"
    later = parse_nightscout_payload({}, [], [], [], [tt], NOW + timedelta(hours=1))
    assert later.treatments.temp_target is None


def test_temp_target_cancel_has_zero_duration() -> None:
    tt = {
        "eventType": "Temporary Target",
        "created_at": _iso(NOW),
        "duration": 0,
        "targetBottom": 140,
    }
    data = parse_nightscout_payload({}, [], [], [], [tt], NOW)
    assert data.treatments.temp_target is None


def test_treatment_derived_values() -> None:
    treatments = [
        {
            "eventType": "Correction Bolus",
            "insulin": 0.4,
            "type": "SMB",
            "date": int((NOW - timedelta(minutes=5)).timestamp() * 1000),
        },
        {
            "eventType": "Meal Bolus",
            "insulin": 4,
            "carbs": 40,
            "created_at": _iso(NOW - timedelta(hours=1)),
        },
        {"eventType": "Insulin Change", "created_at": _iso(NOW - timedelta(days=2))},
        {"eventType": "Pump Battery Change", "created_at": _iso(NOW - timedelta(days=9))},
        {
            "eventType": "Announcement",
            "notes": "Hello",
            "created_at": _iso(NOW - timedelta(hours=3)),
        },
        {
            "eventType": "Temp Basal",
            "absolute": 1.2,
            "duration": 30,
            "created_at": _iso(NOW - timedelta(minutes=5)),
        },
    ]
    data = parse_nightscout_payload({}, [], [], [], treatments, NOW)
    tr = data.treatments
    assert tr.last_bolus is not None and tr.last_bolus.amount == 0.4
    assert tr.last_bolus.bolus_type == "SMB"
    assert tr.last_carbs is not None and tr.last_carbs.amount == 40
    assert tr.last_carbs.at == NOW - timedelta(hours=1)
    assert tr.insulin_changed_at == NOW - timedelta(days=2)
    assert tr.pump_battery_changed_at == NOW - timedelta(days=9)
    assert tr.announcement is not None and tr.announcement.text == "Hello"
    assert data.basal.current == 1.2
    assert data.basal.temp_remaining == 25


def test_trend_and_cgm_device() -> None:
    entries = [
        {
            "type": "sgv",
            "sgv": 100,
            "date": int(NOW.timestamp() * 1000),
            "direction": "Flat",
            "device": "Some CGM",
        }
    ]
    data = parse_nightscout_payload({}, entries, [], [], [], NOW)
    assert data.cgm.direction == "Flat"
    assert data.cgm.device == "Some CGM"
