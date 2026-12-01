"""Whole-output tests for non-AAPS uploaders (made-up data, real upload shapes).

AAPS is covered by test_full_payload.py.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from custom_components.nightscout.parsers import (
    BasalData,
    DeviceData,
    IobParts,
    LoopData,
    Prediction,
    parse_nightscout_payload,
)
from tests.payloads import NOW, ago, iso, ms

ENTRIES = [
    {
        "type": "sgv",
        "sgv": 110,
        "date": ms(ago(minutes=3)),
        "direction": "Flat",
        "device": "share2",
    },
    {"type": "sgv", "sgv": 112, "date": ms(ago(minutes=8)), "direction": "Flat"},
]

# --- Loop (iOS) -----------------------------------------------------------------

LOOP_ROW: dict[str, Any] = {
    "device": "loop://iPhone",
    "created_at": iso(ago(minutes=2)),
    "srvCreated": ms(ago(minutes=2)),
    "loop": {
        "name": "Loop",
        "version": "3.4.0",
        "timestamp": iso(ago(minutes=2)),
        "iob": {"iob": 1.35, "timestamp": iso(ago(minutes=2))},
        "cob": {"cob": 18.5, "timestamp": iso(ago(minutes=2))},
        "predicted": {
            "startDate": iso(ago(minutes=3)),
            "values": [110, 108, 105, 103, 101, 100, 99, 99, 100, 102, 104, 106, 108, 115],
        },
        "enacted": {
            "rate": 0.35,
            "duration": 30,
            "timestamp": iso(ago(minutes=2)),
            "received": True,
        },
        "recommendedBolus": 0,
    },
    "pump": {
        "clock": iso(ago(minutes=2)),
        "reservoir": 102.3,
        "battery": {"percent": 75},
        "manufacturer": "Example Pumps",
        "model": "Dash",
        "suspended": False,
    },
    "uploader": {"name": "iPhone", "battery": 88},
}

LOOP_OVERRIDE = {
    "eventType": "Temporary Override",
    "created_at": iso(ago(minutes=30)),
    "duration": 120,
    "correctionRange": [140, 150],
    "insulinNeedsScaleFactor": 0.7,
    "reason": "Workout",
}


def test_loop_full_output() -> None:
    status = {"version": "15.0.0", "settings": {"units": "mg/dl"}}
    data = parse_nightscout_payload(status, ENTRIES, [LOOP_ROW], [], [LOOP_OVERRIDE], NOW)

    assert data.cgm.glucose == 110
    assert data.cgm.delta == -2.0
    assert data.iob == IobParts(total=1.35)  # Loop publishes only the total
    assert data.cob == 18.5
    assert data.loop == LoopData(
        last_run=ago(minutes=2),
        stale=False,
        eventual_bg=115.0,
        predicted_low=99.0,
        predicted_high=108.0,  # the 110 is from the forecast start, 3 min ago
        prediction=Prediction(
            low=99.0,
            low_in_minutes=27,
            low_curve="Loop",
            high=108.0,
            high_in_minutes=2,
            high_curve="Loop",
            curves=("Loop",),
        ),
    )
    assert data.basal == BasalData(
        current=0.35, scheduled=None, temp_remaining=28, temp_active=True, source="loop"
    )
    assert data.devices == DeviceData(
        reservoir=102.3,
        pump_battery=75.0,
        pump_status=None,
        uploader_battery=88.0,
        uploader_charging=None,
        uploader_device="loop://iPhone",
        uploader_app=None,
    )
    tt = data.treatments.temp_target
    assert tt is not None
    assert (tt.kind, tt.value, tt.insulin_needs_scale_factor) == ("override", 145, 0.7)
    assert tt.ends_at == NOW + timedelta(minutes=90)


# --- OpenAPS rig (oref0) --------------------------------------------------------

OPENAPS_ROW: dict[str, Any] = {
    "device": "openaps://edison",
    "created_at": iso(ago(minutes=1)),
    "openaps": {
        "iob": [
            {"iob": 0.9, "basaliob": -0.15, "activity": 0.01, "time": iso(ago(minutes=1))},
            {"iob": 0.85, "basaliob": -0.14, "time": iso(ago(minutes=-4))},
        ],
        "suggested": {
            "timestamp": iso(ago(minutes=1)),
            "bg": 110,
            "eventualBG": 95,
            "insulinReq": 0,
            "sensitivityRatio": 0.9,
            "ISF": 2.8,  # profile units (mmol/L) on oref0
            "target_bg": 5.6,
            "reason": "Eventual BG 5.3 >= 5.6, temp 0.6 < 0.9U/hr",
            "predBGs": {"IOB": [110, 106, 103, 100, 98, 96, 95], "ZT": [110, 100, 90]},
            "COB": 0,
        },
        "enacted": {
            "rate": 0.6,
            "duration": 30,
            "timestamp": iso(ago(minutes=1)),
            "recieved": True,  # oref0 spelling
        },
    },
    "pump": {"clock": iso(ago(minutes=1)), "reservoir": 77, "battery": {"voltage": 1.38}},
    "uploader": {"batteryVoltage": 4012, "battery": 61},
}

MMOL_PROFILE = [
    {
        "mills": 1,
        "defaultProfile": "Rig",
        "store": {
            "Rig": {
                "units": "mmol",
                "timezone": "UTC",
                "dia": 6,
                "basal": [{"time": "00:00", "value": 0.9}],
                "sens": [{"time": "00:00", "value": 2.8}],
                "carbratio": [{"time": "00:00", "value": 9}],
                "target_low": [{"time": "00:00", "value": 5.6}],
                "target_high": [{"time": "00:00", "value": 5.6}],
            }
        },
    }
]


def test_openaps_rig_full_output_in_mmol() -> None:
    status = {"settings": {"units": "mmol"}}
    data = parse_nightscout_payload(status, ENTRIES, [OPENAPS_ROW], MMOL_PROFILE, [], NOW)

    assert data.glucose_unit == "mmol/L"
    assert data.cgm.glucose == 6.1
    assert data.iob == IobParts(total=0.9, bolus=1.05, basal=-0.15)  # first tick of the list
    assert data.loop.isf == 2.8  # already mmol: not divided again
    assert data.loop.target == 5.6
    assert data.loop.eventual_bg == 5.3
    assert data.loop.prediction is not None
    assert data.loop.prediction.curves == ("IOB",)  # ZT left out
    assert data.basal == BasalData(
        current=0.6, scheduled=0.9, temp_remaining=29, temp_active=True, source="loop"
    )
    assert data.devices.reservoir == 77
    assert data.devices.pump_battery is None  # only a voltage is reported
    assert data.devices.uploader_battery == 61
    assert (data.profile.isf, data.profile.target_low, data.profile.carb_ratio) == (2.8, 5.6, 9.0)
