"""Realistic, made-up Nightscout payloads (shapes taken from AAPS 3.x uploads).

No real person's data. Two uploaders interleave in devicestatus (AAPS and an
xDrip+ phone), as they do on many sites.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

NOW = datetime(2026, 1, 10, 12, 0, 0, tzinfo=UTC)


def iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def ago(**kw: float) -> datetime:
    return NOW - timedelta(**kw)


STATUS: dict[str, Any] = {
    "status": "ok",
    "version": "15.0.0",
    "settings": {
        "units": "mg/dl",
        "thresholds": {"bgHigh": 260, "bgTargetTop": 180, "bgTargetBottom": 80, "bgLow": 55},
    },
}

ENTRIES: list[dict[str, Any]] = [
    {
        "type": "sgv",
        "sgv": 142,
        "date": ms(ago(minutes=2)),
        "dateString": iso(ago(minutes=2)),
        "direction": "FortyFiveUp",
        "device": "Example CGM",
    },
    {"type": "sgv", "sgv": 135, "date": ms(ago(minutes=7)), "direction": "Flat"},
    {"type": "mbg", "mbg": 120, "date": ms(ago(minutes=3))},
]

AAPS_ROW: dict[str, Any] = {
    "app": "AAPS",
    "created_at": iso(ago(minutes=1)),
    "device": "openaps://phone",
    "uploaderBattery": 64,
    "isCharging": False,
    "pump": {
        "clock": iso(ago(minutes=1)),
        "reservoir": 88.5,
        "battery": {"percent": 0},
        "status": {"status": "Closed loop", "timestamp": iso(ago(minutes=6))},
        "extended": {
            "Version": "3.3.0",
            "BaseBasalRate": 0.8,
            "TempBasalAbsoluteRate": 1.6,
            "TempBasalRemaining": 21,
        },
    },
    "openaps": {
        "suggested": {
            "algorithm": "SMB",
            "timestamp": iso(ago(minutes=2)),
            "bg": 142,
            "eventualBG": 168,
            "targetBG": 100,
            "insulinReq": 0.42,
            "sensitivityRatio": 1.12,
            "variable_sens": 38.5,
            "reason": "COB: 0, Dev: 12, ISF: 38.5, Target: 100; Eventual BG 168 >= 100",
            "predBGs": {
                "IOB": [142, 140, 137, 133, 130, 128, 127, 129, 131, 133, 136, 138, 140, 150],
                "UAM": [142, 146, 150, 155, 159, 161, 162],
                "ZT": [142, 120, 90, 70],
            },
            "COB": 0,
            "IOB": 2.31,
        },
        "iob": {"iob": 2.31, "basaliob": 0.45, "activity": 0.02, "time": iso(ago(minutes=2))},
    },
}

XDRIP_ROW: dict[str, Any] = {
    "created_at": iso(NOW),
    "device": "xDrip-phone",
    "uploaderBattery": 51,
}

DEVICESTATUS: list[dict[str, Any]] = [XDRIP_ROW, AAPS_ROW]

PROFILE: list[dict[str, Any]] = [
    {
        "mills": ms(ago(days=30)),
        "defaultProfile": "Old",
        "store": {"Old": {"units": "mg/dl", "basal": [{"time": "00:00", "value": 9.9}]}},
    },
    {
        "mills": ms(ago(days=2)),
        "defaultProfile": "Main",
        "units": "mg/dl",
        "store": {
            "Main": {
                "timezone": "Europe/Warsaw",
                "units": "mg/dl",
                "dia": 5,
                "basal": [
                    {"time": "00:00", "timeAsSeconds": 0, "value": 0.7},
                    {"time": "06:00", "timeAsSeconds": 21600, "value": 0.85},
                    {"time": "22:00", "timeAsSeconds": 79200, "value": 0.6},
                ],
                "sens": [{"time": "00:00", "timeAsSeconds": 0, "value": 45}],
                "carbratio": [{"time": "00:00", "timeAsSeconds": 0, "value": 12}],
                "target_low": [{"time": "00:00", "timeAsSeconds": 0, "value": 95}],
                "target_high": [{"time": "00:00", "timeAsSeconds": 0, "value": 105}],
            }
        },
    },
]

TREATMENTS: list[dict[str, Any]] = [
    {
        "eventType": "Site Change",
        "created_at": iso(ago(days=2, hours=3)),
        "date": ms(ago(days=2, hours=3)),
    },
    {"eventType": "Site Change", "created_at": iso(ago(days=5))},
    {"eventType": "Sensor Change", "created_at": iso(ago(days=6))},
    {"eventType": "Insulin Change", "created_at": iso(ago(days=2, hours=3))},
    {"eventType": "Pump Battery Change", "created_at": iso(ago(days=20))},
    {
        "eventType": "Temporary Target",
        "created_at": iso(ago(minutes=20)),
        "duration": 60,
        "targetBottom": 140,
        "targetTop": 140,
        "reason": "Activity",
        "units": "mg/dl",
    },
    {
        "eventType": "Temp Basal",
        "created_at": iso(ago(minutes=4)),
        "absolute": 1.6,
        "duration": 30,
    },
    {
        "eventType": "Announcement",
        "created_at": iso(ago(hours=3)),
        "notes": "Carbs required: 15 g within 20 minutes",
        "enteredBy": "AAPS",
    },
    {
        "eventType": "Correction Bolus",
        "insulin": 0.35,
        "type": "SMB",
        "date": ms(ago(minutes=9)),
        "created_at": iso(ago(minutes=9)),
    },
    {"eventType": "Meal Bolus", "insulin": 4.5, "carbs": 45, "created_at": iso(ago(hours=2))},
]
