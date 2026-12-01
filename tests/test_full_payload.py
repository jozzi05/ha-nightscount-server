"""Whole-output test on a realistic payload: every parsed value is asserted."""

from __future__ import annotations

from datetime import timedelta

from custom_components.nightscout.parsers import (
    Announcement,
    BasalData,
    Bolus,
    Carbs,
    CgmData,
    DeviceData,
    IobParts,
    LoopData,
    NightscoutData,
    Prediction,
    ProfileData,
    TempTarget,
    Thresholds,
    TreatmentData,
    parse_nightscout_payload,
)
from tests import payloads as p

EXPECTED = NightscoutData(
    glucose_unit="mg/dL",
    nightscout_version="15.0.0",
    active_profile="Main",
    cgm=CgmData(
        glucose=142.0,
        raw_mgdl=142.0,
        delta=7.0,  # no delta on the entry: computed from the previous sgv
        direction="FortyFiveUp",
        last_reading_at=p.ago(minutes=2),
        device="Example CGM",
        stale=False,
    ),
    iob=IobParts(total=2.31, bolus=1.86, basal=0.45),
    cob=0.0,
    devices=DeviceData(
        reservoir=88.5,
        pump_battery=0.0,  # a real 0 must not become "unknown"
        pump_status="Closed loop",
        # Follows the phone running the loop, not the newer xDrip+ row.
        uploader_battery=64.0,
        uploader_charging=False,
        uploader_device="openaps://phone",
        uploader_app="AAPS",
    ),
    loop=LoopData(
        last_run=p.ago(minutes=2),
        stale=False,
        algorithm="SMB",
        reason="COB: 0, Dev: 12, ISF: 38.5, Target: 100; Eventual BG 168 >= 100",
        eventual_bg=168.0,
        predicted_low=127.0,
        predicted_high=162.0,
        prediction=Prediction(
            low=127.0,
            low_in_minutes=28,  # minutes from now; the forecast was made 2 min ago
            low_curve="IOB",
            high=162.0,
            high_in_minutes=28,
            high_curve="UAM",
            curves=("IOB", "UAM"),  # ZT is a what-if curve, never a forecast
        ),
        insulin_required=0.42,
        sensitivity_ratio=1.12,
        isf=38.5,  # ISF keeps one decimal in mg/dL
        target=100.0,
    ),
    basal=BasalData(
        current=1.6,
        scheduled=0.8,  # pump-reported base rate wins over the profile (0.85)
        temp_remaining=20,  # 21 min at pump clock, 1 min ago
        temp_active=True,
        source="pump",
    ),
    profile=ProfileData(
        basal=0.85,  # 12:00 UTC = 13:00 Europe/Warsaw -> 06:00 slot
        isf=45.0,
        carb_ratio=12.0,
        target_low=95.0,
        target_high=105.0,
        dia=5.0,
        name="Main",
        units_mmol=False,
    ),
    treatments=TreatmentData(
        cannula_changed_at=p.ago(days=2, hours=3),
        sensor_started_at=p.ago(days=6),
        insulin_changed_at=p.ago(days=2, hours=3),
        pump_battery_changed_at=p.ago(days=20),
        last_bolus=Bolus(
            amount=0.35, at=p.ago(minutes=9), event_type="Correction Bolus", bolus_type="SMB"
        ),
        last_carbs=Carbs(amount=45.0, at=p.ago(hours=2), event_type="Meal Bolus"),
        temp_target=TempTarget(
            value=140.0,
            target_bottom=140.0,
            target_top=140.0,
            reason="Activity",
            started_at=p.ago(minutes=20),
            ends_at=p.NOW + timedelta(minutes=40),
        ),
        announcement=Announcement(
            text="Carbs required: 15 g within 20 minutes",
            at=p.ago(hours=3),
            entered_by="AAPS",
        ),
    ),
    thresholds=Thresholds(low=55.0, target_low=80.0, target_high=180.0, high=260.0),
)


def _parse() -> NightscoutData:
    return parse_nightscout_payload(
        p.STATUS, p.ENTRIES, p.DEVICESTATUS, p.PROFILE, p.TREATMENTS, p.NOW
    )


def test_full_payload_every_value() -> None:
    assert _parse() == EXPECTED


def test_input_order_does_not_matter() -> None:
    data = parse_nightscout_payload(
        p.STATUS,
        list(reversed(p.ENTRIES)),
        list(reversed(p.DEVICESTATUS)),
        list(reversed(p.PROFILE)),
        list(reversed(p.TREATMENTS)),
        p.NOW,
    )
    assert data == EXPECTED


def test_inputs_are_not_mutated() -> None:
    before = [dict(r) for r in p.DEVICESTATUS], [dict(e) for e in p.ENTRIES]
    _parse()
    assert ([dict(r) for r in p.DEVICESTATUS], [dict(e) for e in p.ENTRIES]) == before


def test_empty_payload_gives_empty_data() -> None:
    assert parse_nightscout_payload({}, [], [], [], [], p.NOW) == NightscoutData(
        glucose_unit="mg/dL"
    )


def test_stale_status_is_not_shown_as_current() -> None:
    """A dead phone: the last status is 2 h old. Loop/pump/uploader values go
    away; the loop's last run stays, flagged stale; treatments still count."""
    later = p.NOW + timedelta(hours=2)
    data = parse_nightscout_payload(
        p.STATUS, p.ENTRIES, p.DEVICESTATUS, p.PROFILE, p.TREATMENTS, later
    )
    assert data.loop == LoopData(last_run=p.ago(minutes=2), stale=True)
    assert data.iob == IobParts()
    assert data.cob is None
    assert data.devices == DeviceData()
    # No live pump data: basal falls back to the profile schedule (15:00 local
    # -> 06:00 slot) and the expired Temp Basal treatment.
    assert data.basal == BasalData(
        current=0.85, scheduled=0.85, temp_remaining=0, temp_active=False, source="treatments"
    )
    assert data.treatments.cannula_changed_at == p.ago(days=2, hours=3)


def test_status_just_inside_the_cutoff_is_current() -> None:
    data = parse_nightscout_payload(
        p.STATUS, p.ENTRIES, p.DEVICESTATUS, p.PROFILE, p.TREATMENTS, p.NOW + timedelta(minutes=13)
    )
    assert data.loop.stale is False
    assert data.iob.total == 2.31
