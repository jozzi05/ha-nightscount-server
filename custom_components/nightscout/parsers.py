"""Pure parsing logic for Nightscout API payloads (no Home Assistant imports).

``parse_nightscout_payload`` turns the raw REST responses into a typed
``NightscoutData``. It is split into one builder per area (CGM, loop, basal,
profile, treatments, devices, thresholds); each builder is a pure function of
its inputs and is unit tested on its own.

Glucose values are stored in the Nightscout display unit (``glucose_unit``).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MMOL_CONVERSION = 18.0182
# Epoch values above this are milliseconds, below it seconds.
EPOCH_MS_THRESHOLD = 1e12
# Pump "age" fields above this many minutes (~2 years) are treated as garbage.
MAX_AGE_MINUTES = 1e6
# Loop / pump / uploader status older than this is not shown as current
# (3 missed 5-minute loop cycles). Nightscout keeps the last status forever,
# so without a cutoff a dead phone would leave hours-old IOB "available".
STALE_AFTER = timedelta(minutes=15)

JsonDict = dict[str, Any]
Predicate = Callable[[JsonDict], bool]


# --- Generic helpers --------------------------------------------------------


def parse_iso_dt(value: object) -> datetime | None:
    """Parse Nightscout-style date fields (epoch s/ms or ISO string) to UTC."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None
        sec = float(value) / 1000.0 if value > EPOCH_MS_THRESHOLD else float(value)
        try:
            return datetime.fromtimestamp(sec, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)  # handles "Z" on Python 3.11+
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)
    return None


def _num(value: object) -> float | None:
    """Finite float from a number or numeric string; ``None`` otherwise."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        try:
            result = float(value)
        except ValueError:
            return None
    else:
        return None
    return result if math.isfinite(result) else None


def _dict(value: object) -> JsonDict:
    """``value`` if it is a dict, else an empty dict (for safe ``.get`` chains)."""
    return value if isinstance(value, dict) else {}


def _get_nested(data: JsonDict, *keys: str) -> Any:
    cur: Any = data
    for key in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(key)
    return cur


def _first_num(data: JsonDict, paths: Iterable[tuple[str, ...]]) -> float | None:
    for path in paths:
        value = _num(_get_nested(data, *path))
        if value is not None:
            return value
    return None


def _first_not_none(*values: float | None) -> float | None:
    """First value that is not ``None`` (unlike ``or``, keeps a real 0)."""
    return next((v for v in values if v is not None), None)


def _str(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _unit_is_mmol(unit: object) -> bool:
    return "mmol" in str(unit or "").lower()


def to_display_bg(value: object, mmol: bool, *, source_mmol: bool = False) -> float | None:
    """Convert a glucose value (mg/dL unless ``source_mmol``) to the display unit."""
    v = _num(value)
    if v is None:
        return None
    if source_mmol and not mmol:
        v *= MMOL_CONVERSION
    elif not source_mmol and mmol:
        v /= MMOL_CONVERSION
    return round(v, 1) if mmol else round(v, 0)


def _settings(status: JsonDict) -> JsonDict:
    return _dict(status.get("settings"))


def units_mmol(status: JsonDict) -> bool:
    return _unit_is_mmol(_settings(status).get("units"))


# --- Time ---------------------------------------------------------------------

# Timestamps more than this far in the future (uploader clock ahead, or data
# entered for later) are not treated as current.
MAX_FUTURE_SKEW = timedelta(minutes=5)
# A CGM reading older than this is not shown as current glucose (Nightscout
# itself warns at 15 minutes).
CGM_STALE_AFTER = timedelta(minutes=15)
# Nightscout: sgv values below 39 are CGM status codes (sensor warm-up, no
# antenna, calibration needed...), not glucose. 39 means "LOW" (below range).
SGV_MIN_VALID = 39


def _ms_to_seconds(value: float) -> float:
    return value / 1000.0 if value > EPOCH_MS_THRESHOLD else value


def _is_current(ts: float | None, now: datetime, max_age: timedelta) -> bool:
    """``ts`` (epoch seconds) is within ``max_age`` and not too far ahead."""
    if ts is None:
        return False
    return (now - max_age).timestamp() <= ts <= (now + MAX_FUTURE_SKEW).timestamp()


# --- Entries (CGM) ----------------------------------------------------------


def entry_timestamp(entry: JsonDict) -> datetime | None:
    # ``date`` (epoch ms) is unambiguous; ``dateString`` may lack an offset.
    return parse_iso_dt(entry.get("date")) or parse_iso_dt(entry.get("dateString"))


def _entry_sort_ts(entry: JsonDict) -> float:
    dt = entry_timestamp(entry)
    return dt.timestamp() if dt else 0.0


def first_sgv_entries(entries: list[JsonDict]) -> list[JsonDict]:
    sgv = [
        e
        for e in entries
        if isinstance(e, dict)
        and str(e.get("type", "")).lower() == "sgv"
        and _num(e.get("sgv")) is not None
    ]
    sgv.sort(key=_entry_sort_ts, reverse=True)
    return sgv


@dataclass(frozen=True, slots=True)
class CgmData:
    """Latest CGM reading. Only ``last_reading_at`` / ``device`` when stale."""

    glucose: float | None = None
    raw_mgdl: float | None = None
    delta: float | None = None
    direction: str | None = None
    last_reading_at: datetime | None = None
    device: str | None = None
    stale: bool | None = None
    # CGM status code (sgv < 39) of the newest entry; glucose is then unknown.
    status_code: int | None = None


DELTA_MINUTES = 5.0
# Accept a previous reading this many minutes back for a per-5-minute delta.
DELTA_WINDOW = (2.5, 7.5)


def _computed_delta(latest_at: datetime, latest_mgdl: float, older: list[JsonDict]) -> float | None:
    """mg/dL per 5 minutes from the reading closest to 5 minutes earlier.

    Skips duplicates (same time) and gaps; works for 1- and 5-minute CGMs.
    """
    best: tuple[float, float, float] | None = None  # (distance to 5 min, minutes, mg/dL)
    for entry in older:
        at, value = entry_timestamp(entry), _num(entry.get("sgv"))
        if at is None or value is None or value < SGV_MIN_VALID:
            continue
        minutes = (latest_at - at).total_seconds() / 60.0
        if DELTA_WINDOW[0] <= minutes <= DELTA_WINDOW[1]:
            candidate = (abs(minutes - DELTA_MINUTES), minutes, value)
            if best is None or candidate < best:
                best = candidate
    if best is None:
        return None
    _, minutes, value = best
    return (latest_mgdl - value) * DELTA_MINUTES / minutes


def build_cgm(entries: list[JsonDict], mmol: bool, now: datetime) -> CgmData:
    sgv_entries = [
        e
        for e in first_sgv_entries(entries)
        if (at := entry_timestamp(e)) is None or at <= now + MAX_FUTURE_SKEW
    ]
    if not sgv_entries:
        return CgmData()
    latest = sgv_entries[0]
    latest_at = entry_timestamp(latest)
    device = _str(latest.get("device"))
    if latest_at is None or now - latest_at > CGM_STALE_AFTER:
        return CgmData(last_reading_at=latest_at, device=device, stale=True)

    raw_mgdl = _num(latest.get("sgv"))
    if raw_mgdl is not None and raw_mgdl < SGV_MIN_VALID:
        # A status code is not a measurement: no glucose, no delta, no trend.
        return CgmData(
            last_reading_at=latest_at, device=device, stale=False, status_code=int(raw_mgdl)
        )
    delta_mgdl = _num(latest.get("delta"))
    if delta_mgdl is None and raw_mgdl is not None:
        delta_mgdl = _computed_delta(latest_at, raw_mgdl, sgv_entries[1:])
    delta: float | None = None
    if delta_mgdl is not None:
        delta = round(delta_mgdl / MMOL_CONVERSION, 2) if mmol else round(delta_mgdl, 1)

    return CgmData(
        glucose=to_display_bg(raw_mgdl, mmol),
        raw_mgdl=raw_mgdl,
        delta=delta,
        direction=_str(latest.get("direction")),
        last_reading_at=latest_at,
        device=device,
        stale=False,
    )


# --- Devicestatus -----------------------------------------------------------


def devicestatus_sort_ts(row: JsonDict) -> float:
    """When the row was received: Nightscout's ``srvCreated`` if present, else
    the uploader's ``created_at`` / ``date`` (which depends on the phone clock)."""
    srv = _num(row.get("srvCreated"))
    if srv is not None:
        return _ms_to_seconds(srv)
    for key in ("created_at", "date"):
        v = row.get(key)
        if isinstance(v, str):
            dt = parse_iso_dt(v)
            if dt:
                return dt.timestamp()
        else:
            n = _num(v)
            if n is not None:
                return _ms_to_seconds(n)
    return 0.0


def latest_row(rows: Iterable[JsonDict], predicate: Predicate) -> JsonDict | None:
    """Newest devicestatus row matching ``predicate`` (uploaders may interleave)."""
    matching = [r for r in rows if isinstance(r, dict) and predicate(r)]
    return max(matching, key=devicestatus_sort_ts, default=None)


@dataclass(frozen=True, slots=True)
class DeviceStatusRows:
    """Newest devicestatus row for each kind of data."""

    # Current rows only (received within STALE_AFTER, not in the future):
    # these drive current values.
    openaps: JsonDict | None = None
    loop: JsonDict | None = None
    pump: JsonDict | None = None
    uploader_row: JsonDict | None = None
    # Newest rows regardless of age: for "when did the loop last run" and for
    # pump fields that carry their own timestamps.
    last_openaps: JsonDict | None = None
    last_loop: JsonDict | None = None
    newest_pump_or_any: JsonDict | None = None


def _has_loop(row: JsonDict) -> bool:
    # An empty ``openaps: {}`` (seen from AAPS) must not hide an older real row.
    return bool(_dict(row.get("openaps"))) or bool(_dict(row.get("loop")))


def _has_pump(row: JsonDict) -> bool:
    return bool(_dict(row.get("pump")))


def _loop_parts(row: JsonDict | None) -> tuple[JsonDict | None, JsonDict | None]:
    if row is None:
        return None, None
    openaps = _normalize_openaps(_dict(row.get("openaps")))
    return openaps or None, _dict(row.get("loop")) or None


def _loop_is_current(row: JsonDict, now: datetime) -> bool:
    """A row received now can carry an old loop result (queued upload)."""
    last_run = loop_last_run(*_loop_parts(row))
    return last_run is None or _is_current(last_run.timestamp(), now, STALE_AFTER)


def _pump_is_current(pump: JsonDict, now: datetime) -> bool:
    """A new row can carry old pump data; ``pump.clock`` says when it was read."""
    clock = parse_iso_dt(pump.get("clock"))
    return clock is None or _is_current(clock.timestamp(), now, STALE_AFTER)


def split_devicestatus(rows: list[JsonDict], now: datetime) -> DeviceStatusRows:
    ceiling = (now + MAX_FUTURE_SKEW).timestamp()
    not_future = [r for r in rows if devicestatus_sort_ts(r) <= ceiling]
    current = [r for r in not_future if _is_current(devicestatus_sort_ts(r), now, STALE_AFTER)]

    loop_row = latest_row(current, lambda r: _has_loop(r) and _loop_is_current(r, now))
    openaps, loop = _loop_parts(loop_row)
    last_openaps, last_loop = _loop_parts(latest_row(not_future, _has_loop))

    pump_row = latest_row(current, _has_pump)
    pump = _dict(pump_row.get("pump")) if pump_row else {}

    # Follow the phone running the loop, so the battery does not jump between
    # uploaders (e.g. AAPS and xDrip+ phones); else the newest uploader.
    battery_rows = [r for r in current if parse_uploader_battery(r) is not None]
    loop_device = loop_row.get("device") if loop_row else None
    same_phone = [r for r in battery_rows if loop_device and r.get("device") == loop_device]

    return DeviceStatusRows(
        openaps=openaps,
        loop=loop,
        pump=pump if pump and _pump_is_current(pump, now) else None,
        uploader_row=latest_row(same_phone or battery_rows, lambda r: True),
        last_openaps=last_openaps,
        last_loop=last_loop,
        newest_pump_or_any=latest_row(not_future, _has_pump)
        or latest_row(not_future, lambda r: True),
    )


def _normalize_openaps(openaps: JsonDict) -> JsonDict:
    """oref0 rigs post ``iob`` as a list of IOB ticks; the first one is "now"."""
    iob = openaps.get("iob")
    if isinstance(iob, list):
        first = next((i for i in iob if isinstance(i, dict)), None)
        return {**openaps, "iob": first or {}}
    return openaps


def iob_from_openaps(openaps: JsonDict) -> float | None:
    return _first_num(
        openaps,
        (("iob", "iob"), ("iob", "iobWithTempBasal"), ("enacted", "iob"), ("suggested", "iob")),
    )


def cob_from_openaps(openaps: JsonDict) -> float | None:
    return _first_num(
        openaps,
        (
            ("cob", "cob"),
            ("enacted", "COB"),
            ("enacted", "cob"),
            ("suggested", "COB"),
            ("suggested", "cob"),
        ),
    )


@dataclass(frozen=True, slots=True)
class IobParts:
    """Insulin on board in units.

    * ``total``: everything still active = bolus + basal. This is the value
      AAPS / Trio / Loop show as "IOB" and the Nightscout IOB pill shows.
    * ``basal``: *net* insulin from temp basals relative to the scheduled
      basal (oref ``basaliob``). Negative after a low temp or suspend.
    * ``bolus``: total minus basal (all boluses, including SMBs).

    Loop only publishes the total.
    """

    total: float | None = None
    bolus: float | None = None
    basal: float | None = None


def parse_iob_parts(openaps: JsonDict | None, loop: JsonDict | None) -> IobParts:
    total: float | None = None
    basal: float | None = None
    if openaps:
        total = iob_from_openaps(openaps)
        basal = _num(_get_nested(openaps, "iob", "basaliob"))
    if total is None and loop:
        total = _num(_get_nested(loop, "iob", "iob"))
    bolus = round(total - basal, 3) if total is not None and basal is not None else None
    return IobParts(total=total, bolus=bolus, basal=basal)


def parse_cob(openaps: JsonDict | None, loop: JsonDict | None) -> float | None:
    cob = cob_from_openaps(openaps) if openaps else None
    if cob is None and loop:
        cob = _num(_get_nested(loop, "cob", "cob"))
    return cob


def parse_pump_battery_percent(devicestatus: JsonDict) -> float | None:
    """Battery reported by the pump itself (never the uploader phone)."""
    pump = _dict(devicestatus.get("pump"))
    pct = _num(_get_nested(pump, "battery", "percent"))
    if pct is not None:
        return pct
    return _first_not_none(_num(pump.get("batteryPercent")), _num(pump.get("battery_percent")))


def parse_uploader_battery(devicestatus: JsonDict) -> float | None:
    """Battery of the uploader device (phone running AAPS / Loop / xDrip+)."""
    pct = _num(devicestatus.get("uploaderBattery"))
    if pct is not None:
        return pct
    return _num(_get_nested(devicestatus, "uploader", "battery"))


def parse_reservoir(devicestatus: JsonDict) -> float | None:
    pump = _dict(devicestatus.get("pump"))
    res = _num(pump.get("reservoir"))
    if res is not None:
        return res
    ext = _dict(pump.get("extended"))
    return _first_not_none(_num(ext.get("reservoir")), _num(ext.get("Reservoir")))


def _age_to_timestamp(pump: JsonDict, minutes: object) -> datetime | None:
    age = _num(minutes)
    clock = parse_iso_dt(pump.get("clock"))
    if age is None or clock is None or not 0 < age < MAX_AGE_MINUTES:
        return None
    return clock - timedelta(minutes=age)


def parse_cannula_timestamp(devicestatus: JsonDict) -> datetime | None:
    """Infer last infusion site change time from devicestatus pump payload.

    We intentionally do **not** use generic pump.status timestamps or bolus times:
    those update on every uplink and look like "now", which caused the cannula
    sensor to drift every poll.
    """
    pump = _dict(devicestatus.get("pump"))
    ext = _dict(pump.get("extended"))
    for key in ("cannulaAge", "CannulaAge", "siteAge", "SiteAge"):
        dt = _age_to_timestamp(pump, ext.get(key))
        if dt:
            return dt
    # Explicit cannula-only fields (avoid generic Timestamp — often bolus/uplink time).
    for key in ("lastCannulaChange", "LastCannulaChange", "cannulaTimestamp"):
        dt = parse_iso_dt(ext.get(key))
        if dt:
            return dt
    return None


def parse_sensor_timestamp(devicestatus: JsonDict) -> datetime | None:
    pump = _dict(devicestatus.get("pump"))
    ext = _dict(pump.get("extended"))
    for key in ("sensorAge", "SensorAge"):
        dt = _age_to_timestamp(pump, ext.get(key))
        if dt:
            return dt
    return parse_iso_dt(ext.get("sensorStart") or ext.get("SensorStart"))


@dataclass(frozen=True, slots=True)
class DeviceData:
    reservoir: float | None = None
    pump_battery: float | None = None
    pump_status: str | None = None
    uploader_battery: float | None = None
    uploader_charging: bool | None = None
    uploader_device: str | None = None
    uploader_app: str | None = None


def build_devices(rows: DeviceStatusRows) -> DeviceData:
    pump = rows.pump or {}
    status = pump.get("status")
    pump_status = _str(status.get("status")) if isinstance(status, dict) else _str(status)
    pump_doc = {"pump": pump}
    up = rows.uploader_row or {}
    charging = up.get("isCharging")
    return DeviceData(
        reservoir=parse_reservoir(pump_doc) if rows.pump else None,
        pump_battery=parse_pump_battery_percent(pump_doc) if rows.pump else None,
        pump_status=pump_status,
        uploader_battery=parse_uploader_battery(up) if up else None,
        uploader_charging=charging if isinstance(charging, bool) else None,
        uploader_device=_str(up.get("device")),
        uploader_app=_str(up.get("app")),
    )


# --- Loop / algorithm -------------------------------------------------------

PREDICTION_HORIZON_MIN = 60
PREDICTION_STEP_MIN = 5
# Curves oref (AAPS / Trio / OpenAPS) publishes in ``predBGs``. ZT ("zero temp")
# is a what-if curve, not a forecast, so it is left out of min/max.
OREF_PREDICTION_CURVES = ("IOB", "COB", "UAM")
REASON_MAX_LEN = 1000


def _result_time(result: JsonDict) -> datetime | None:
    return parse_iso_dt(result.get("timestamp") or result.get("deliverAt"))


def _oref_result(openaps: JsonDict) -> JsonDict | None:
    """Most recent of ``suggested`` / ``enacted``."""
    results = [r for r in (openaps.get("suggested"), openaps.get("enacted")) if isinstance(r, dict)]
    epoch = datetime.min.replace(tzinfo=UTC)
    return max(results, key=lambda r: _result_time(r) or epoch, default=None)


def loop_last_run(openaps: JsonDict | None, loop: JsonDict | None) -> datetime | None:
    times: list[datetime] = []
    if openaps:
        for key in ("suggested", "enacted"):
            dt = _result_time(_dict(openaps.get(key)))
            if dt:
                times.append(dt)
    if loop:
        dt = parse_iso_dt(loop.get("timestamp"))
        if dt:
            times.append(dt)
    return max(times, default=None)


@dataclass(frozen=True, slots=True)
class Prediction:
    """Forecast extremes (mg/dL) within the horizon."""

    low: float
    low_in_minutes: int
    low_curve: str
    high: float
    high_in_minutes: int
    high_curve: str
    curves: tuple[str, ...]


def _curve_points(
    values: object, horizon_min: int, offset_min: float = 0.0
) -> list[tuple[int, float]]:
    """``(minutes_from_now, mg/dL)`` for the next ``horizon_min`` minutes.

    Point ``i`` is ``i * 5`` minutes after the forecast start; ``offset_min``
    is how long ago that was, so past points are dropped.
    """
    if not isinstance(values, list):
        return []
    points: list[tuple[int, float]] = []
    for index, raw in enumerate(values):
        minutes = index * PREDICTION_STEP_MIN - offset_min
        if minutes < 0:
            continue
        if minutes > horizon_min:
            break
        value = _num(raw)
        if value is not None:
            points.append((round(minutes), value))
    return points


def _minutes_since(start: datetime | None, now: datetime | None) -> float:
    if start is None or now is None:
        return 0.0
    return max(0.0, (now - start).total_seconds() / 60.0)


def prediction_summary(
    openaps: JsonDict | None,
    loop: JsonDict | None,
    horizon_min: int = PREDICTION_HORIZON_MIN,
    now: datetime | None = None,
) -> Prediction | None:
    """Forecast extremes over the next ``horizon_min`` minutes from ``now``."""
    curves: dict[str, list[tuple[int, float]]] = {}
    if openaps:
        result = _dict(_oref_result(openaps))
        offset = _minutes_since(_result_time(result), now)
        pred = _dict(result.get("predBGs"))
        for name in OREF_PREDICTION_CURVES:
            points = _curve_points(pred.get(name), horizon_min, offset)
            if points:
                curves[name] = points
    if not curves and loop:
        predicted = _dict(loop.get("predicted"))
        start = parse_iso_dt(predicted.get("startDate")) or parse_iso_dt(loop.get("timestamp"))
        points = _curve_points(predicted.get("values"), horizon_min, _minutes_since(start, now))
        if points:
            curves["Loop"] = points
    if not curves:
        return None
    low_curve, low_points = min(curves.items(), key=lambda kv: min(v for _, v in kv[1]))
    high_curve, high_points = max(curves.items(), key=lambda kv: max(v for _, v in kv[1]))
    low_at, low = min(low_points, key=lambda p: p[1])
    high_at, high = max(high_points, key=lambda p: p[1])
    return Prediction(
        low=low,
        low_in_minutes=low_at,
        low_curve=low_curve,
        high=high,
        high_in_minutes=high_at,
        high_curve=high_curve,
        curves=tuple(sorted(curves)),
    )


def eventual_bg(openaps: JsonDict | None, loop: JsonDict | None) -> float | None:
    if openaps:
        value = _num(_dict(_oref_result(openaps)).get("eventualBG"))
        if value is not None:
            return value
    if loop:
        values = _get_nested(loop, "predicted", "values")
        if isinstance(values, list) and values:
            return _num(values[-1])
    return None


@dataclass(frozen=True, slots=True)
class LoopData:
    """Closed-loop algorithm output. Glucose values in display units."""

    last_run: datetime | None = None
    # True when the newest loop status is older than STALE_AFTER; the other
    # values are then None so they show as unavailable, not as current.
    stale: bool | None = None
    algorithm: str | None = None
    reason: str | None = None
    eventual_bg: float | None = None
    predicted_low: float | None = None
    predicted_high: float | None = None
    prediction: Prediction | None = None
    insulin_required: float | None = None
    sensitivity_ratio: float | None = None
    isf: float | None = None
    target: float | None = None


def to_display_isf(value: object, mmol: bool, *, source_mmol: bool = False) -> float | None:
    """ISF (glucose per U) in the display unit, without integer rounding."""
    v = _num(value)
    if v is None:
        return None
    if source_mmol and not mmol:
        v *= MMOL_CONVERSION
    elif not source_mmol and mmol:
        v /= MMOL_CONVERSION
    return round(v, 2) if mmol else round(v, 1)


# Fallback when the unit of a glucose value is not stated: mg/dL targets and
# ISFs are practically never this low, mmol/L values never this high.
MMOL_MAGNITUDE_LIMIT = 30.0


def _looks_mmol(value: float | None) -> bool | None:
    return None if value is None else value < MMOL_MAGNITUDE_LIMIT


def build_loop(
    rows: DeviceStatusRows, mmol: bool, profile_mmol: bool, now: datetime | None = None
) -> LoopData:
    """``profile_mmol``: unit of the Nightscout profile. oref0 / Trio write
    ``ISF`` and ``target_bg`` in profile units; AAPS writes ``variable_sens``
    and ``targetBG`` in mg/dL."""
    last_run = loop_last_run(rows.last_openaps, rows.last_loop)
    openaps, loop = rows.openaps, rows.loop
    if openaps is None and loop is None:
        had_loop = rows.last_openaps is not None or rows.last_loop is not None
        return LoopData(last_run=last_run, stale=True if had_loop else None)
    result = _oref_result(openaps) if openaps else None
    reason = None
    if result:
        reason = _str(result.get("reason"))
    elif loop:
        reason = _str(loop.get("failureReason"))
    prediction = prediction_summary(openaps, loop, now=now)
    res = result or {}

    isf: float | None = None
    variable_sens = _num(res.get("variable_sens"))
    if variable_sens is not None:
        isf = to_display_isf(variable_sens, mmol)
    elif (oref_isf := _num(res.get("ISF"))) is not None:
        isf = to_display_isf(oref_isf, mmol, source_mmol=profile_mmol)

    target = to_display_bg(res.get("targetBG"), mmol)
    if target is None and (oref_target := _num(res.get("target_bg"))) is not None:
        target = to_display_bg(oref_target, mmol, source_mmol=profile_mmol)

    return LoopData(
        last_run=last_run,
        stale=False,
        algorithm=_str(res.get("algorithm")),
        reason=reason[:REASON_MAX_LEN] if reason else None,
        eventual_bg=to_display_bg(eventual_bg(openaps, loop), mmol),
        predicted_low=to_display_bg(prediction.low, mmol) if prediction else None,
        predicted_high=to_display_bg(prediction.high, mmol) if prediction else None,
        prediction=prediction,
        insulin_required=_num(res.get("insulinReq")),
        sensitivity_ratio=_num(res.get("sensitivityRatio")),
        isf=isf,
        target=target,
    )


# --- Profile ----------------------------------------------------------------

PROFILE_SWITCH_EVENT_TYPES = ("Profile Switch",)
SECONDS_PER_DAY = 86400
MS_PER_HOUR = 3_600_000


def _profile_doc_millis(doc: JsonDict) -> float:
    mills = _num(doc.get("mills"))
    if mills is not None:
        return mills
    start = parse_iso_dt(doc.get("startDate"))
    return start.timestamp() * 1000 if start else 0.0


def _latest_profile_doc(profile_payload: object) -> JsonDict | None:
    if isinstance(profile_payload, list):
        docs = [p for p in profile_payload if isinstance(p, dict)]
        return max(docs, key=_profile_doc_millis, default=None)
    return profile_payload if isinstance(profile_payload, dict) else None


def parse_active_profile(profile_payload: object, status: JsonDict) -> str | None:
    doc = _latest_profile_doc(profile_payload)
    if doc:
        name = _str(doc.get("defaultProfile") or doc.get("defaultprofile"))
        if name:
            return name
    settings = _settings(status)
    return _str(settings.get("profile") or settings.get("defaultProfile"))


def _slot_start(slot: JsonDict) -> int | None:
    start = _num(slot.get("timeAsSeconds"))
    if start is not None:
        return int(start)
    try:
        hh, mm = str(slot.get("time", "")).split(":")[:2]
        return int(hh) * 3600 + int(mm) * 60
    except ValueError:
        return None


def schedule_value(schedule: object, seconds: int) -> float | None:
    """Value active ``seconds`` after local midnight in a Nightscout schedule."""
    if not isinstance(schedule, list):
        return None
    slots: list[tuple[int, float]] = []
    for slot in schedule:
        if not isinstance(slot, dict):
            continue
        start, value = _slot_start(slot), _num(slot.get("value"))
        if start is not None and value is not None:
            slots.append((start, value))
    if not slots:
        return None
    started = [slot for slot in slots if slot[0] <= seconds]
    # Before the first slot of the day, the previous day's last slot still runs.
    return max(started or slots)[1]


@dataclass(frozen=True, slots=True)
class ProfileData:
    """Values scheduled in the active profile right now, in display units.

    Includes an active Profile Switch's percentage and timeshift, applied the
    way Nightscout does (``lib/profilefunctions.js``). Loop / Trio overrides
    are not applied here (see the temporary target).
    """

    basal: float | None = None
    isf: float | None = None
    carb_ratio: float | None = None
    target_low: float | None = None
    target_high: float | None = None
    dia: float | None = None
    name: str | None = None
    percentage: float | None = None
    timeshift_hours: int | None = None
    units_mmol: bool | None = None


@dataclass(frozen=True, slots=True)
class _ProfileSource:
    name: str | None
    store: JsonDict
    percentage: float = 100.0
    # Lookup time = local time + direction * shift hours.
    shift_hours: int = 0
    direction: int = -1


def _active_profile_switch(
    treatments: list[JsonDict], now: datetime, doc: JsonDict | None
) -> JsonDict | None:
    """Newest Profile Switch that has started and is permanent (duration 0)
    or still running; an expired temporary switch falls back to an older one.

    As in Nightscout, switches made before the profile document was saved
    no longer apply.
    """
    doc_start = _profile_doc_millis(doc) if doc else 0.0
    switches = [
        t
        for t in treatments
        if _event_type(t) == "profile switch"
        and (start := _treatment_datetime(t)) is not None
        and start <= now
        and _treatment_event_millis(t) >= doc_start
    ]
    switches.sort(key=_treatment_event_millis, reverse=True)
    for switch in switches:
        start = _treatment_datetime(switch)
        duration = _num(switch.get("duration")) or 0.0
        if start is not None and (duration <= 0 or now < start + timedelta(minutes=duration)):
            return switch
    return None


def _profile_json(switch: JsonDict) -> JsonDict:
    raw = switch.get("profileJson")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return _dict(raw)


def _profile_source(doc: JsonDict | None, switch: JsonDict | None) -> _ProfileSource | None:
    store_map = _dict(doc.get("store")) if doc else {}
    default_name = _str(doc.get("defaultProfile") or doc.get("defaultprofile")) if doc else None
    if switch:
        name = _str(switch.get("profile"))
        name = name.split("@@@@@")[0] if name else None
        embedded = _profile_json(switch)
        percentage = _num(switch.get("percentage")) or 100.0
        timeshift = _num(switch.get("timeshift")) or 0.0
        if switch.get("CircadianPercentageProfile"):
            # AAPS 2.x: timeshift in hours, lookup time shifted forward.
            store = embedded or (_dict(store_map.get(name)) if name else {})
            if store:
                return _ProfileSource(name, store, percentage, int(timeshift) % 24, +1)
        elif embedded:
            # AAPS 3.x: unscaled profile embedded; timeshift in milliseconds,
            # lookup time shifted back by whole hours.
            hours = int(timeshift / MS_PER_HOUR) % 24
            return _ProfileSource(name, embedded, percentage, hours, -1)
        elif name and _dict(store_map.get(name)):
            return _ProfileSource(name, _dict(store_map[name]))
    if default_name and _dict(store_map.get(default_name)):
        return _ProfileSource(default_name, _dict(store_map[default_name]))
    return None


def _store_units_mmol(store: JsonDict, doc: JsonDict | None, display_mmol: bool) -> bool:
    unit = store.get("units") or (doc or {}).get("units")
    if unit:
        return _unit_is_mmol(unit)
    target = _first_not_none(
        schedule_value(store.get("target_low"), 0), schedule_value(store.get("target_high"), 0)
    )
    guess = _looks_mmol(target)
    return display_mmol if guess is None else guess


def _profile_timezone(store: JsonDict, default_tz: tzinfo) -> tzinfo:
    name = store.get("timezone")
    if not isinstance(name, str) or not name:
        return default_tz
    try:
        return ZoneInfo(name)
    # OSError: a tzdata directory name ("America") raises IsADirectoryError /
    # PermissionError instead of ZoneInfoNotFoundError on Python < 3.13.
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return default_tz


def build_profile(
    profile_payload: object,
    now: datetime,
    mmol: bool,
    *,
    treatments: list[JsonDict] | None = None,
    default_tz: tzinfo = UTC,
) -> ProfileData:
    doc = _latest_profile_doc(profile_payload)
    switch = _active_profile_switch(treatments or [], now, doc)
    source = _profile_source(doc, switch)
    if source is None:
        return ProfileData()
    store = source.store
    local = now.astimezone(_profile_timezone(store, default_tz))
    secs = local.hour * 3600 + local.minute * 60 + local.second
    secs = (secs + source.direction * source.shift_hours * 3600) % SECONDS_PER_DAY
    src_mmol = _store_units_mmol(store, doc, mmol)
    factor = source.percentage / 100.0

    def value(key: str) -> float | None:
        return schedule_value(store.get(key), secs)

    def scaled(raw: float | None, by: float) -> float | None:
        return None if raw is None or by == 0 else raw * by

    basal = scaled(value("basal"), factor)
    carb_ratio = scaled(value("carbratio"), 1 / factor if factor else 0)
    sens = scaled(value("sens"), 1 / factor if factor else 0)
    switched = switch is not None and source.name is not None and doc is not None
    return ProfileData(
        basal=round(basal, 3) if basal is not None else None,
        isf=to_display_isf(sens, mmol, source_mmol=src_mmol),
        carb_ratio=round(carb_ratio, 2) if carb_ratio is not None else None,
        target_low=to_display_bg(value("target_low"), mmol, source_mmol=src_mmol),
        target_high=to_display_bg(value("target_high"), mmol, source_mmol=src_mmol),
        dia=_num(store.get("dia")),
        name=source.name,
        percentage=source.percentage if switched else None,
        timeshift_hours=source.shift_hours if switched else None,
        units_mmol=src_mmol,
    )


# --- Treatments -------------------------------------------------------------

# Nightscout Careportal event types. The coordinator queries exactly these
# names (the server filter is an exact, case-sensitive match), so the parser
# must not expect any other spelling.
SITE_CHANGE_EVENT_TYPES = ("Site Change",)
SENSOR_START_EVENT_TYPES = ("Sensor Start", "Sensor Change")
INSULIN_CHANGE_EVENT_TYPES = ("Insulin Change",)
PUMP_BATTERY_CHANGE_EVENT_TYPES = ("Pump Battery Change",)
CHANGE_EVENT_TYPES = (
    *SITE_CHANGE_EVENT_TYPES,
    *SENSOR_START_EVENT_TYPES,
    *INSULIN_CHANGE_EVENT_TYPES,
    *PUMP_BATTERY_CHANGE_EVENT_TYPES,
)


def _event_type(t: JsonDict) -> str:
    return str(t.get("eventType", "")).strip().lower()


def event_type_in(names: Iterable[str]) -> Predicate:
    wanted = frozenset(n.lower() for n in names)
    return lambda t: _event_type(t) in wanted


def _treatment_datetime(t: JsonDict) -> datetime | None:
    """Event time of a treatment (``mills``/``date`` ms, else ISO strings)."""
    for key in ("mills", "date"):
        v = t.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return parse_iso_dt(v)
    for key in ("created_at", "timestamp", "dateString"):
        dt = parse_iso_dt(t.get(key))
        if dt:
            return dt
    return None


def _treatment_event_millis(t: JsonDict) -> float:
    dt = _treatment_datetime(t)
    return dt.timestamp() * 1000.0 if dt else 0.0


def latest_treatment(treatments: Iterable[JsonDict], predicate: Predicate) -> JsonDict | None:
    candidates = [t for t in treatments if isinstance(t, dict) and predicate(t)]
    return max(candidates, key=_treatment_event_millis, default=None)


def _latest_time(treatments: Iterable[JsonDict], predicate: Predicate) -> datetime | None:
    t = latest_treatment(treatments, predicate)
    return _treatment_datetime(t) if t else None


def latest_site_change_from_treatments(treatments: list[JsonDict]) -> datetime | None:
    """Timestamp of the most recent treatment that marks a site change."""
    return _latest_time(treatments, event_type_in(SITE_CHANGE_EVENT_TYPES))


def latest_sensor_start_from_treatments(treatments: list[JsonDict]) -> datetime | None:
    """Timestamp of the most recent Sensor Start / Sensor Change treatment."""
    return _latest_time(treatments, event_type_in(SENSOR_START_EVENT_TYPES))


def _has_positive(key: str) -> Predicate:
    return lambda t: (_num(t.get(key)) or 0.0) > 0


@dataclass(frozen=True, slots=True)
class Bolus:
    amount: float
    at: datetime | None
    event_type: str | None
    bolus_type: str | None


@dataclass(frozen=True, slots=True)
class Carbs:
    amount: float
    at: datetime | None
    event_type: str | None


@dataclass(frozen=True, slots=True)
class TempTarget:
    """Running temporary target or Loop / Trio override, display units."""

    value: float | None
    target_bottom: float | None
    target_top: float | None
    reason: str | None
    started_at: datetime
    ends_at: datetime | None  # None: indefinite override
    kind: str = "temporary_target"  # or "override"
    insulin_needs_scale_factor: float | None = None


@dataclass(frozen=True, slots=True)
class Announcement:
    text: str | None
    at: datetime | None
    entered_by: str | None


def last_bolus(treatments: list[JsonDict]) -> Bolus | None:
    t = latest_treatment(treatments, _has_positive("insulin"))
    amount = _num(t.get("insulin")) if t else None
    if t is None or amount is None:
        return None
    return Bolus(amount, _treatment_datetime(t), _str(t.get("eventType")), _str(t.get("type")))


def last_carbs(treatments: list[JsonDict]) -> Carbs | None:
    t = latest_treatment(treatments, _has_positive("carbs"))
    amount = _num(t.get("carbs")) if t else None
    if t is None or amount is None:
        return None
    return Carbs(amount, _treatment_datetime(t), _str(t.get("eventType")))


TEMP_TARGET_EVENT_TYPES = ("Temporary Target",)
# Loop: "Temporary Override" (with correctionRange, may be indefinite).
# Trio: "Exercise" entered by Trio (preset name in notes, no target; an
# indefinite override is uploaded as 30 days).
OVERRIDE_EVENT_TYPES = ("Temporary Override", "Exercise")


def _target_range(t: JsonDict, override: bool) -> tuple[float | None, float | None]:
    if override:
        rng = t.get("correctionRange")
        if isinstance(rng, list) and len(rng) == 2:
            return _num(rng[0]), _num(rng[1])
        return None, None
    return _num(t.get("targetBottom")), _num(t.get("targetTop"))


def _is_override(t: JsonDict) -> bool:
    event_type = _event_type(t)
    if event_type == "exercise":
        # A Careportal "Exercise" note is not an override.
        return str(t.get("enteredBy") or "").lower() == "trio"
    return event_type == "temporary override"


def active_temp_target(treatments: list[JsonDict], now: datetime, mmol: bool) -> TempTarget | None:
    """Running temporary target, else running Loop / Trio override, else ``None``.

    Each kind is judged by its own newest entry, so an expired temporary
    target does not hide a running override. A temporary target with duration
    0 cancels; an override can be indefinite. Targets scheduled to start later
    are not active yet.
    """
    started = [t for t in treatments if (at := _treatment_datetime(t)) is not None and at <= now]
    temp_target = latest_treatment(started, event_type_in(TEMP_TARGET_EVENT_TYPES))
    override = latest_treatment(started, _is_override)
    for t in (temp_target, override):
        active = _active_target(t, now, mmol) if t else None
        if active is not None:
            return active
    return None


def _active_target(t: JsonDict, now: datetime, mmol: bool) -> TempTarget | None:
    start = _treatment_datetime(t)
    if start is None:
        return None
    override = _is_override(t)
    duration = _num(t.get("duration")) or 0.0
    indefinite = override and t.get("durationType") == "indefinite"
    if not indefinite and duration <= 0:
        return None
    end = None if indefinite else start + timedelta(minutes=duration)
    if end is not None and now >= end:
        return None

    low, high = _target_range(t, override)
    known_raw = [v for v in (low, high) if v is not None]
    if t.get("units"):
        src_mmol = _unit_is_mmol(t.get("units"))
    else:
        src_mmol = bool(_looks_mmol(max(known_raw))) if known_raw else False
    bottom = to_display_bg(low, mmol, source_mmol=src_mmol)
    top = to_display_bg(high, mmol, source_mmol=src_mmol)
    known = [v for v in (bottom, top) if v is not None]
    if not known and not override:
        return None
    mean = sum(known) / len(known) if known else None
    value = None if mean is None else (round(mean, 1) if mmol else round(mean, 0))
    return TempTarget(
        value=value,
        target_bottom=bottom,
        target_top=top,
        reason=_str(t.get("reason")) or _str(t.get("notes")),
        started_at=start,
        ends_at=end,
        kind="override" if override else "temporary_target",
        insulin_needs_scale_factor=_num(t.get("insulinNeedsScaleFactor")),
    )


def last_announcement(treatments: list[JsonDict]) -> Announcement | None:
    t = latest_treatment(treatments, event_type_in(["Announcement"]))
    if not t:
        return None
    notes = _str(t.get("notes"))
    return Announcement(
        text=notes[:255] if notes else None,
        at=_treatment_datetime(t),
        entered_by=_str(t.get("enteredBy")),
    )


@dataclass(frozen=True, slots=True)
class TreatmentData:
    cannula_changed_at: datetime | None = None
    sensor_started_at: datetime | None = None
    insulin_changed_at: datetime | None = None
    pump_battery_changed_at: datetime | None = None
    last_bolus: Bolus | None = None
    last_carbs: Carbs | None = None
    temp_target: TempTarget | None = None
    announcement: Announcement | None = None


def build_treatments(
    treatments: list[JsonDict], rows: DeviceStatusRows, now: datetime, mmol: bool
) -> TreatmentData:
    # Treatments first; devicestatus pump fields are a fallback for uploaders
    # that do not log Site Change / Sensor Start treatments.
    fallback = {"pump": rows.pump} if rows.pump else (rows.newest_pump_or_any or {})
    return TreatmentData(
        cannula_changed_at=latest_site_change_from_treatments(treatments)
        or parse_cannula_timestamp(fallback),
        sensor_started_at=latest_sensor_start_from_treatments(treatments)
        or parse_sensor_timestamp(fallback),
        insulin_changed_at=_latest_time(treatments, event_type_in(INSULIN_CHANGE_EVENT_TYPES)),
        pump_battery_changed_at=_latest_time(
            treatments, event_type_in(PUMP_BATTERY_CHANGE_EVENT_TYPES)
        ),
        last_bolus=last_bolus(treatments),
        last_carbs=last_carbs(treatments),
        temp_target=active_temp_target(treatments, now, mmol),
        announcement=last_announcement(treatments),
    )


# --- Basal ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TempBasal:
    """Temp basal state. ``rate`` is ``None`` when we know none is running."""

    rate: float | None
    remaining: float | None
    source: str


def _temp_from_pump(pump: JsonDict | None, now: datetime) -> TempBasal | None:
    """AAPS publishes the live temp basal in ``pump.extended``."""
    if not pump:
        return None
    ext = _dict(pump.get("extended"))
    if "BaseBasalRate" not in ext and "TempBasalAbsoluteRate" not in ext:
        return None
    rate = _num(ext.get("TempBasalAbsoluteRate"))
    remaining = _num(ext.get("TempBasalRemaining"))
    clock = parse_iso_dt(pump.get("clock"))
    if remaining is not None and clock is not None:
        # ``TempBasalRemaining`` was computed at upload time (``pump.clock``).
        remaining -= max(0.0, (now - clock).total_seconds() / 60.0)
    if rate is None or (remaining is not None and remaining <= 0):
        return TempBasal(rate=None, remaining=0, source="pump")
    return TempBasal(
        rate=rate,
        remaining=round(remaining) if remaining is not None else None,
        source="pump",
    )


def temp_basal_now(
    pump: JsonDict | None,
    openaps: JsonDict | None,
    loop: JsonDict | None,
    treatments: list[JsonDict],
    now: datetime,
) -> TempBasal | None:
    """Active temp basal from the pump, else the newest treatment / loop enactment."""
    from_pump = _temp_from_pump(pump, now)
    if from_pump:
        return from_pump

    candidates: list[tuple[datetime, float, float, str]] = []
    t = latest_treatment(treatments, event_type_in(["Temp Basal"]))
    if t:
        start = _treatment_datetime(t)
        rate = _num(t.get("absolute"))
        if rate is None:
            rate = _num(t.get("rate"))
        duration = _num(t.get("duration"))
        if start and rate is not None and duration is not None:
            candidates.append((start, rate, duration, "treatments"))
    for source in (openaps, loop):
        enacted = _dict(source.get("enacted")) if source else {}
        # The pump did not accept it (Loop "received"; oref0 / Trio "recieved").
        if enacted.get("received") is False or enacted.get("recieved") is False:
            continue
        start = parse_iso_dt(enacted.get("timestamp"))
        rate = _num(enacted.get("rate"))
        duration = _num(enacted.get("duration"))
        if start and rate is not None and duration is not None:
            candidates.append((start, rate, duration, "loop"))
    if not candidates:
        return None
    start, rate, duration, source_name = max(candidates, key=lambda c: c[0])
    remaining = duration - (now - start).total_seconds() / 60.0
    if remaining <= 0:
        return TempBasal(rate=None, remaining=0, source=source_name)
    return TempBasal(rate=rate, remaining=round(remaining), source=source_name)


@dataclass(frozen=True, slots=True)
class BasalData:
    current: float | None = None
    scheduled: float | None = None
    temp_remaining: float | None = None
    temp_active: bool | None = None
    source: str | None = None


def build_basal(
    rows: DeviceStatusRows, profile: ProfileData, treatments: list[JsonDict], now: datetime
) -> BasalData:
    ext = _dict(rows.pump.get("extended")) if rows.pump else {}
    scheduled = _num(ext.get("BaseBasalRate"))
    if scheduled is None:
        scheduled = profile.basal
    temp = temp_basal_now(rows.pump, rows.openaps, rows.loop, treatments, now)
    if temp is None:
        return BasalData(current=scheduled, scheduled=scheduled)
    return BasalData(
        current=temp.rate if temp.rate is not None else scheduled,
        scheduled=scheduled,
        temp_remaining=temp.remaining,
        temp_active=temp.rate is not None,
        source=temp.source,
    )


# --- Thresholds -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Nightscout alarm thresholds, display units."""

    low: float | None = None
    target_low: float | None = None
    target_high: float | None = None
    high: float | None = None


def build_thresholds(status: JsonDict, mmol: bool) -> Thresholds:
    # Nightscout stores thresholds in mg/dL regardless of the display unit.
    raw = _dict(_settings(status).get("thresholds"))
    return Thresholds(
        low=to_display_bg(raw.get("bgLow"), mmol),
        target_low=to_display_bg(raw.get("bgTargetBottom"), mmol),
        target_high=to_display_bg(raw.get("bgTargetTop"), mmol),
        high=to_display_bg(raw.get("bgHigh"), mmol),
    )


# --- Result -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NightscoutData:
    """Normalized Nightscout data for sensors."""

    glucose_unit: str
    nightscout_version: str | None = None
    active_profile: str | None = None
    cgm: CgmData = field(default_factory=CgmData)
    iob: IobParts = field(default_factory=IobParts)
    cob: float | None = None
    devices: DeviceData = field(default_factory=DeviceData)
    loop: LoopData = field(default_factory=LoopData)
    basal: BasalData = field(default_factory=BasalData)
    profile: ProfileData = field(default_factory=ProfileData)
    treatments: TreatmentData = field(default_factory=TreatmentData)
    thresholds: Thresholds = field(default_factory=Thresholds)

    # Shortcuts kept for the diagnostics / card code paths.
    @property
    def glucose(self) -> float | None:
        return self.cgm.glucose

    @property
    def last_reading_at(self) -> datetime | None:
        return self.cgm.last_reading_at


def parse_nightscout_payload(
    status: JsonDict,
    entries_list: list[JsonDict],
    ds_list: list[JsonDict],
    profile_raw: object,
    treatments_list: list[JsonDict] | None = None,
    now: datetime | None = None,
    *,
    default_tz: tzinfo = UTC,
) -> NightscoutData:
    """Build NightscoutData from raw API JSON.

    ``default_tz`` is used when the profile has no (valid) time zone; the
    coordinator passes Home Assistant's.
    """
    now = now or datetime.now(tz=UTC)
    ceiling = now + MAX_FUTURE_SKEW
    # Future-dated treatments (AAPS eCarbs, carbs entered for later, scheduled
    # targets) are not "last" or "active" yet.
    treatments = [
        t
        for t in (treatments_list or [])
        if isinstance(t, dict) and ((at := _treatment_datetime(t)) is None or at <= ceiling)
    ]
    mmol = units_mmol(status)
    rows = split_devicestatus([r for r in ds_list if isinstance(r, dict)], now)
    entries = [e for e in entries_list if isinstance(e, dict)]
    profile = build_profile(profile_raw, now, mmol, treatments=treatments, default_tz=default_tz)
    profile_mmol = profile.units_mmol if profile.units_mmol is not None else mmol
    return NightscoutData(
        glucose_unit="mmol/L" if mmol else "mg/dL",
        nightscout_version=_str(status.get("version")),
        active_profile=profile.name or parse_active_profile(profile_raw, status),
        cgm=build_cgm(entries, mmol, now),
        iob=parse_iob_parts(rows.openaps, rows.loop),
        cob=parse_cob(rows.openaps, rows.loop),
        devices=build_devices(rows),
        loop=build_loop(rows, mmol, profile_mmol, now),
        basal=build_basal(rows, profile, treatments, now),
        profile=profile,
        treatments=build_treatments(treatments, rows, now, mmol),
        thresholds=build_thresholds(status, mmol),
    )
