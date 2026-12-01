"""Profile: Profile Switch (as Nightscout applies it), time zones, units, ISF."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.nightscout.parsers import (
    MMOL_CONVERSION,
    build_profile,
    parse_nightscout_payload,
)
from tests.payloads import NOW, ago, iso, ms

# NOW = 2026-01-10 12:00 UTC = 13:00 Europe/Warsaw.
STORE: dict[str, Any] = {
    "timezone": "Europe/Warsaw",
    "units": "mg/dl",
    "dia": 5,
    "basal": [
        {"time": "00:00", "value": 0.5},
        {"time": "11:00", "value": 1.0},
        {"time": "13:00", "value": 2.0},
    ],
    "sens": [{"time": "00:00", "value": 50}],
    "carbratio": [{"time": "00:00", "value": 10}],
    "target_low": [{"time": "00:00", "value": 100}],
    "target_high": [{"time": "00:00", "value": 110}],
}
PROFILE = [
    {"mills": 1, "defaultProfile": "Main", "store": {"Main": STORE, "Sport": {**STORE, "dia": 4}}}
]


def _switch(**fields: Any) -> dict[str, Any]:
    return {"eventType": "Profile Switch", "created_at": iso(ago(hours=1)), **fields}


def test_no_switch_uses_default_profile() -> None:
    p = build_profile(PROFILE, NOW, mmol=False)
    assert (p.name, p.basal, p.isf, p.carb_ratio, p.percentage) == ("Main", 2.0, 50.0, 10.0, None)


def test_aaps3_switch_applies_percentage_and_timeshift() -> None:
    switch = _switch(
        profile="Main",
        profileJson=json.dumps(STORE),
        percentage=120,
        timeshift=2 * 3_600_000,  # milliseconds; lookup time 13:00 - 2 h = 11:00
    )
    p = build_profile(PROFILE, NOW, mmol=False, treatments=[switch])
    assert p.basal == 1.2  # 1.0 * 120 %
    assert p.isf == round(50 / 1.2, 1)  # ISF and carb ratio divided by the percentage
    assert p.carb_ratio == round(10 / 1.2, 2)
    assert (p.target_low, p.target_high) == (100, 110)  # targets not scaled
    assert (p.percentage, p.timeshift_hours) == (120, 2)


def test_aaps2_ccp_switch_shifts_forward_in_hours() -> None:
    switch = _switch(profile="Main", CircadianPercentageProfile=True, percentage=100, timeshift=-2)
    p = build_profile(PROFILE, NOW, mmol=False, treatments=[switch])
    assert p.basal == 1.0  # 13:00 + (-2 h) = 11:00 slot


def test_plain_switch_changes_profile_by_name() -> None:
    p = build_profile(
        PROFILE, NOW, mmol=False, treatments=[_switch(profile="Sport", percentage=150)]
    )
    assert (p.name, p.dia, p.basal) == ("Sport", 4, 2.0)  # no profileJson: no scaling


def test_expired_temporary_switch_falls_back_to_older_permanent_one() -> None:
    permanent = _switch(profile="Sport", created_at=iso(ago(days=3)), duration=0)
    expired = _switch(profile="Main", profileJson=STORE, percentage=50, duration=30)
    p = build_profile(PROFILE, NOW, mmol=False, treatments=[permanent, expired])
    assert p.name == "Sport"


def test_switch_before_the_profile_document_no_longer_applies() -> None:
    """As in Nightscout: saving the profile again ends older switches."""
    saved = [{**PROFILE[0], "mills": ms(ago(days=1))}]
    old = _switch(profile="Sport", created_at=iso(ago(days=3)), duration=0)
    assert build_profile(saved, NOW, mmol=False, treatments=[old]).name == "Main"
    newer = _switch(profile="Sport", duration=0)
    assert build_profile(saved, NOW, mmol=False, treatments=[newer]).name == "Sport"


def test_profile_document_with_only_start_date() -> None:
    old = {"mills": ms(ago(days=30)), "defaultProfile": "Main", "store": {"Main": STORE}}
    new = {"startDate": iso(ago(days=1)), "defaultProfile": "Sport", "store": {"Sport": STORE}}
    assert build_profile([old, new], NOW, mmol=False).name == "Sport"


def test_future_switch_is_ignored() -> None:
    future = _switch(profile="Sport", created_at=iso(NOW + timedelta(minutes=2)))
    assert build_profile(PROFILE, NOW, mmol=False, treatments=[future]).name == "Main"


def test_active_profile_follows_the_switch() -> None:
    data = parse_nightscout_payload({}, [], [], PROFILE, [_switch(profile="Sport")], NOW)
    assert data.active_profile == "Sport"


def test_missing_timezone_uses_default_tz() -> None:
    store = {**STORE, "timezone": None}
    profile = [{"mills": 1, "defaultProfile": "Main", "store": {"Main": store}}]
    # 12:00 UTC = 07:00 in New York -> 00:00 slot
    p = build_profile(profile, NOW, mmol=False, default_tz=ZoneInfo("America/New_York"))
    assert p.basal == 0.5


@pytest.mark.parametrize("bad", ["America", "Not/AZone", "GMT+01:00", 123])
def test_invalid_timezone_falls_back(bad: object) -> None:
    store = {**STORE, "timezone": bad}
    profile = [{"mills": 1, "defaultProfile": "Main", "store": {"Main": store}}]
    p = build_profile(profile, NOW, mmol=False, default_tz=ZoneInfo("Europe/Warsaw"))
    assert p.basal == 2.0


def test_mmol_profile_without_units_is_detected() -> None:
    store = {
        **STORE,
        "units": None,
        "sens": [{"time": "00:00", "value": 2.5}],
        "target_low": [{"time": "00:00", "value": 5.5}],
        "target_high": [{"time": "00:00", "value": 6.0}],
    }
    profile = [{"mills": 1, "defaultProfile": "Main", "store": {"Main": store}}]
    p = build_profile(profile, NOW, mmol=False)
    assert p.units_mmol is True
    assert p.target_low == round(5.5 * MMOL_CONVERSION, 0)
    assert p.isf == round(2.5 * MMOL_CONVERSION, 1)


# --- Algorithm ISF / target units ---------------------------------------------


def _loop_status(suggested: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "created_at": iso(ago(minutes=1)),
            "srvCreated": ms(ago(minutes=1)),
            "openaps": {"suggested": {"timestamp": iso(ago(minutes=1)), **suggested}},
        }
    ]


def test_aaps_variable_sens_is_mgdl() -> None:
    status = {"settings": {"units": "mmol"}}
    profile = [
        {"mills": 1, "defaultProfile": "Main", "store": {"Main": {**STORE, "units": "mmol"}}}
    ]
    data = parse_nightscout_payload(
        status, [], _loop_status({"variable_sens": 45.0, "targetBG": 99}), profile, [], NOW
    )
    assert data.loop.isf == round(45 / MMOL_CONVERSION, 2)
    assert data.loop.target == round(99 / MMOL_CONVERSION, 1)


def test_oref0_isf_and_target_are_in_profile_units() -> None:
    status = {"settings": {"units": "mmol"}}
    profile = [
        {"mills": 1, "defaultProfile": "Main", "store": {"Main": {**STORE, "units": "mmol"}}}
    ]
    data = parse_nightscout_payload(
        status, [], _loop_status({"ISF": 2.5, "target_bg": 5.5}), profile, [], NOW
    )
    assert data.loop.isf == 2.5  # not divided by 18 a second time
    assert data.loop.target == 5.5
