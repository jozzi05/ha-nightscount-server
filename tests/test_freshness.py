"""What counts as current: CGM, devicestatus clocks, future treatments, delta."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from custom_components.nightscout.parsers import CgmData, parse_nightscout_payload
from tests.payloads import NOW, ago, iso, ms


def _sgv(minutes_ago: float, value: float, **extra: Any) -> dict[str, Any]:
    return {"type": "sgv", "sgv": value, "date": ms(ago(minutes=minutes_ago)), **extra}


def _cgm(entries: list[Any]) -> CgmData:
    return parse_nightscout_payload({}, entries, [], [], [], NOW).cgm


# --- CGM ---------------------------------------------------------------------


def test_stale_glucose_keeps_only_the_reading_time() -> None:
    cgm = _cgm([_sgv(20, 140, direction="Flat", device="CGM")])
    assert cgm == CgmData(last_reading_at=ago(minutes=20), device="CGM", stale=True)


def test_glucose_just_inside_cutoff_is_current() -> None:
    assert _cgm([_sgv(14, 140)]).glucose == 140


def test_future_reading_is_ignored() -> None:
    cgm = _cgm([_sgv(-30, 999), _sgv(2, 140)])
    assert (cgm.glucose, cgm.last_reading_at) == (140, ago(minutes=2))


def test_cgm_status_code_is_not_glucose() -> None:
    """sgv < 39 is a status code (warm-up, no antenna...): no glucose, delta or trend."""
    cgm = _cgm([_sgv(1, 5, direction="NOT COMPUTABLE", device="CGM"), _sgv(6, 120)])
    assert cgm == CgmData(last_reading_at=ago(minutes=1), device="CGM", stale=False, status_code=5)


def test_low_39_is_glucose() -> None:
    """39 is the CGM's "LOW" (below range): still a real, very low reading."""
    assert _cgm([_sgv(1, 39)]).glucose == 39


def test_delta_skips_status_codes() -> None:
    assert _cgm([_sgv(1, 120), _sgv(6, 9)]).delta is None


def test_junk_entries_do_not_fail_the_update() -> None:
    assert _cgm([None, "x", {"type": "sgv"}, _sgv(1, 120)]).glucose == 120


def test_date_wins_over_offsetless_date_string() -> None:
    entry = _sgv(1, 120, dateString="2026-01-10T13:59:00")  # local time, no offset
    assert _cgm([entry]).last_reading_at == ago(minutes=1)


@pytest.mark.parametrize(
    ("entries", "delta"),
    [
        ([_sgv(1, 130), _sgv(6, 120)], 10.0),  # 5-minute CGM
        ([_sgv(0, 125), _sgv(1, 124), _sgv(2, 123), _sgv(3, 122), _sgv(4, 121), _sgv(5, 120)], 5.0),
        ([_sgv(1, 130), _sgv(1, 130), _sgv(6, 120)], 10.0),  # duplicate upload skipped
        ([_sgv(1, 130), _sgv(5, 126)], 5.0),  # 4 min apart: scaled to per 5 min
        ([_sgv(1, 130), _sgv(121, 100)], None),  # 2 h gap: no delta
    ],
)
def test_delta_is_per_five_minutes(entries: list[dict[str, Any]], delta: float | None) -> None:
    assert _cgm(entries).delta == delta


# --- Devicestatus clocks -----------------------------------------------------


def _loop_row(**fields: Any) -> dict[str, Any]:
    return {"openaps": {"iob": {"iob": 1.0, "basaliob": 0.1}}, **fields}


def test_server_receipt_time_beats_phone_clock() -> None:
    # Phone clock 2 h fast, server received it 20 min ago: stale.
    row = _loop_row(created_at=iso(NOW + timedelta(hours=2)), srvCreated=ms(ago(minutes=20)))
    data = parse_nightscout_payload({}, [], [row], [], [], NOW)
    assert data.iob.total is None
    assert data.loop.stale is True


def test_offsetless_created_at_rescued_by_server_time() -> None:
    row = _loop_row(created_at="2026-01-10T13:58:00", srvCreated=ms(ago(minutes=2)))
    assert parse_nightscout_payload({}, [], [row], [], [], NOW).iob.total == 1.0


@pytest.mark.parametrize(("minutes_ahead", "current"), [(4, True), (20, False)])
def test_future_rows_beyond_skew_are_not_current(minutes_ahead: int, current: bool) -> None:
    row = _loop_row(created_at=iso(NOW + timedelta(minutes=minutes_ahead)))
    data = parse_nightscout_payload({}, [], [row], [], [], NOW)
    assert (data.iob.total is not None) is current


def test_new_row_with_old_pump_reading_is_not_current() -> None:
    row = {
        "created_at": iso(NOW),
        "pump": {"clock": iso(ago(hours=1)), "reservoir": 50, "extended": {"BaseBasalRate": 1}},
    }
    data = parse_nightscout_payload({}, [], [row], [], [], NOW)
    assert data.devices.reservoir is None


def test_new_row_with_old_loop_result_is_not_current() -> None:
    """A queued upload arrives now, but the loop ran an hour ago."""
    suggested = {"timestamp": iso(ago(hours=1)), "IOB": 1.0}
    row = {"created_at": iso(NOW), "openaps": {"suggested": suggested, "iob": {"iob": 1.0}}}
    data = parse_nightscout_payload({}, [], [row], [], [], NOW)
    assert data.iob.total is None
    assert (data.loop.last_run, data.loop.stale) == (ago(hours=1), True)


def test_empty_openaps_row_does_not_hide_older_real_row() -> None:
    real = _loop_row(created_at=iso(ago(minutes=4)))
    empty = {"created_at": iso(ago(minutes=1)), "openaps": {}}
    assert parse_nightscout_payload({}, [], [real, empty], [], [], NOW).iob.total == 1.0


# --- Future treatments -------------------------------------------------------


def test_future_carbs_are_not_last_carbs() -> None:
    treatments = [
        {"eventType": "Carb Correction", "carbs": 20, "created_at": iso(NOW + timedelta(hours=1))},
        {"eventType": "Meal Bolus", "carbs": 40, "insulin": 4, "created_at": iso(ago(hours=1))},
    ]
    last = parse_nightscout_payload({}, [], [], [], treatments, NOW).treatments.last_carbs
    assert last is not None and (last.amount, last.at) == (40, ago(hours=1))


def test_scheduled_temp_target_is_not_active_yet() -> None:
    tt = {
        "eventType": "Temporary Target",
        "created_at": iso(NOW + timedelta(minutes=3)),  # within skew, but not started
        "duration": 60,
        "targetBottom": 140,
        "targetTop": 140,
    }
    assert parse_nightscout_payload({}, [], [], [], [tt], NOW).treatments.temp_target is None


def test_unreceived_oref_enactment_is_ignored() -> None:
    openaps = {
        "enacted": {
            "rate": 0,
            "duration": 30,
            "timestamp": iso(ago(minutes=1)),
            "recieved": False,  # oref0 / Trio spelling
        }
    }
    row = {"created_at": iso(ago(minutes=1)), "openaps": openaps}
    data = parse_nightscout_payload({}, [], [row], [], [], NOW)
    assert data.basal.temp_active is None


# --- Overrides ---------------------------------------------------------------


def test_loop_override_is_a_temp_target() -> None:
    override = {
        "eventType": "Temporary Override",
        "created_at": iso(ago(minutes=10)),
        "duration": 60,
        "correctionRange": [140, 160],
        "insulinNeedsScaleFactor": 0.8,
        "reason": "Running",
    }
    tt = parse_nightscout_payload({}, [], [], [], [override], NOW).treatments.temp_target
    assert tt is not None
    assert (tt.kind, tt.value, tt.target_bottom, tt.target_top) == ("override", 150, 140, 160)
    assert (tt.insulin_needs_scale_factor, tt.reason) == (0.8, "Running")
    assert tt.ends_at == NOW + timedelta(minutes=50)


def test_indefinite_override_without_range() -> None:
    override = {
        "eventType": "Temporary Override",
        "created_at": iso(ago(days=1)),
        "durationType": "indefinite",
        "insulinNeedsScaleFactor": 1.2,
    }
    tt = parse_nightscout_payload({}, [], [], [], [override], NOW).treatments.temp_target
    assert tt is not None
    assert (tt.value, tt.ends_at, tt.insulin_needs_scale_factor) == (None, None, 1.2)


INDEFINITE_OVERRIDE = {
    "eventType": "Temporary Override",
    "created_at": iso(ago(days=1)),
    "durationType": "indefinite",
    "correctionRange": [150, 150],
}


def test_expired_temp_target_does_not_hide_a_running_override() -> None:
    expired = {
        "eventType": "Temporary Target",
        "created_at": iso(ago(hours=1)),
        "duration": 30,
        "targetBottom": 120,
        "targetTop": 120,
    }
    cancel = {"eventType": "Temporary Target", "created_at": iso(ago(minutes=5)), "duration": 0}
    for newer in (expired, cancel):
        tt = parse_nightscout_payload({}, [], [], [], [INDEFINITE_OVERRIDE, newer], NOW)
        assert tt.treatments.temp_target is not None
        assert tt.treatments.temp_target.kind == "override"


def test_running_temp_target_wins_over_override() -> None:
    running = {
        "eventType": "Temporary Target",
        "created_at": iso(ago(minutes=10)),
        "duration": 60,
        "targetBottom": 90,
        "targetTop": 90,
    }
    data = parse_nightscout_payload({}, [], [], [], [INDEFINITE_OVERRIDE, running], NOW)
    tt = data.treatments.temp_target
    assert tt is not None and (tt.kind, tt.value) == ("temporary_target", 90)


def test_trio_override() -> None:
    """Trio uploads overrides as "Exercise" (preset name in notes, no target)."""
    trio = {
        "eventType": "Exercise",
        "created_at": iso(ago(hours=2)),
        "duration": 43200,  # Trio's "indefinite": 30 days
        "enteredBy": "Trio",
        "notes": "Sport",
    }
    tt = parse_nightscout_payload({}, [], [], [], [trio], NOW).treatments.temp_target
    assert tt is not None
    assert (tt.kind, tt.reason, tt.value) == ("override", "Sport", None)
    assert tt.ends_at == ago(hours=2) + timedelta(days=30)


def test_careportal_exercise_is_not_an_override() -> None:
    note = {
        "eventType": "Exercise",
        "created_at": iso(ago(minutes=10)),
        "duration": 60,
        "enteredBy": "Careportal",
    }
    assert parse_nightscout_payload({}, [], [], [], [note], NOW).treatments.temp_target is None


def test_temp_target_units_guessed_from_size() -> None:
    tt = {
        "eventType": "Temporary Target",
        "created_at": iso(ago(minutes=1)),
        "duration": 30,
        "targetBottom": 7.0,  # no "units": clearly mmol/L
        "targetTop": 7.0,
    }
    data = parse_nightscout_payload({}, [], [], [], [tt], NOW)
    assert data.treatments.temp_target is not None
    assert data.treatments.temp_target.value == 126  # displayed in mg/dL
