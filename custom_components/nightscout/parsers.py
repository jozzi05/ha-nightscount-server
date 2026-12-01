"""Pure parsing logic for Nightscout API payloads (no Home Assistant imports)."""

from __future__ import annotations

from dataclasses import dataclass, field
try:
    from datetime import UTC, datetime, timedelta
except ImportError:
    from datetime import datetime, timedelta, timezone

    UTC = timezone.utc
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MMOL_CONVERSION = 18.0182


def parse_iso_dt(value: Any) -> datetime | None:
    """Parse Nightscout-style date fields to UTC datetime."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        sec = float(value) / 1000.0 if value > 1e12 else float(value)
        return datetime.fromtimestamp(sec, tz=UTC)
    if isinstance(value, str):
        try:
            raw = value.replace("Z", "+00:00")
            dt = datetime.fromisoformat(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC)
        except (ValueError, TypeError):
            return None
    return None


def _get_nested(data: dict[str, Any], *keys: str | int, default: Any = None) -> Any:
    cur: Any = data
    for key in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(key)
        if cur is None:
            return default
    return cur


def _entry_sort_ts(entry: dict[str, Any]) -> float:
    d = entry.get("date")
    if isinstance(d, (int, float)):
        return float(d)
    ds = entry.get("dateString")
    dt = parse_iso_dt(ds)
    return dt.timestamp() * 1000 if dt else 0.0


def entry_timestamp(entry: dict[str, Any]) -> datetime | None:
    dt = parse_iso_dt(entry.get("dateString"))
    if dt:
        return dt
    d = entry.get("date")
    return parse_iso_dt(d)


def first_sgv_entries(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sgv = [e for e in entries if str(e.get("type", "")).lower() == "sgv"]
    sgv.sort(key=_entry_sort_ts, reverse=True)
    return sgv


def iob_from_openaps(openaps: dict[str, Any]) -> float | None:
    for path in (
        ("iob", "iob"),
        ("iob", "iobWithTempBasal"),
        ("enacted", "iob"),
        ("suggested", "iob"),
    ):
        v = _get_nested(openaps, *path)
        if isinstance(v, (int, float)):
            return float(v)
    return None


def cob_from_openaps(openaps: dict[str, Any]) -> float | None:
    for path in (
        ("cob", "cob"),
        ("enacted", "COB"),
        ("enacted", "cob"),
        ("suggested", "COB"),
        ("suggested", "cob"),
    ):
        v = _get_nested(openaps, *path)
        if isinstance(v, (int, float)):
            return float(v)
    return None


def devicestatus_sort_ts(row: dict[str, Any]) -> float:
    for key in ("created_at", "date"):
        v = row.get(key)
        if isinstance(v, (int, float)):
            return float(v) / 1000.0 if v > 1e12 else float(v)
        if isinstance(v, str):
            dt = parse_iso_dt(v)
            if dt:
                return dt.timestamp()
    return 0.0


def latest_devicestatus_payload(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not rows:
        return None
    rows.sort(key=devicestatus_sort_ts, reverse=True)
    return rows[0]


def parse_pump_battery_percent(devicestatus: dict[str, Any]) -> float | None:
    pump = devicestatus.get("pump")
    if isinstance(pump, dict):
        bat = pump.get("battery")
        if isinstance(bat, dict):
            pct = bat.get("percent")
            if isinstance(pct, (int, float)):
                return float(pct)
        pct = pump.get("batteryPercent") or pump.get("battery_percent")
        if isinstance(pct, (int, float)):
            return float(pct)
    # ``uploaderBattery`` is the phone / uploader, not the pump: see parse_uploader_battery.
    return None


def parse_uploader_battery(devicestatus: dict[str, Any]) -> float | None:
    """Battery of the uploader device (phone running AAPS / Loop / xDrip+)."""
    upload = devicestatus.get("uploaderBattery")
    if isinstance(upload, (int, float)):
        return float(upload)
    upl = devicestatus.get("uploader")
    if isinstance(upl, dict) and isinstance(upl.get("battery"), (int, float)):
        return float(upl["battery"])
    return None


def parse_reservoir(devicestatus: dict[str, Any]) -> float | None:
    pump = devicestatus.get("pump")
    if isinstance(pump, dict):
        res = pump.get("reservoir")
        if isinstance(res, (int, float)):
            return float(res)
        ext = pump.get("extended")
        if isinstance(ext, dict):
            res = ext.get("reservoir") or ext.get("Reservoir")
            if isinstance(res, (int, float)):
                return float(res)
    return None


def parse_cannula_timestamp(devicestatus: dict[str, Any]) -> datetime | None:
    """Infer last infusion site change time from devicestatus pump payload.

    We intentionally do **not** use generic pump.status timestamps or bolus times:
    those update on every uplink and look like \"now\", which caused the cannula
    sensor to drift every poll.
    """
    pump = devicestatus.get("pump")
    if isinstance(pump, dict):
        ext = pump.get("extended")
        if isinstance(ext, dict):
            for key in ("cannulaAge", "CannulaAge", "siteAge", "SiteAge"):
                raw = ext.get(key)
                if isinstance(raw, (int, float)) and 0 < raw < 1e6:
                    clk = parse_iso_dt(pump.get("clock"))
                    if clk:
                        return clk - timedelta(minutes=float(raw))
            # Explicit cannula-only fields (avoid generic Timestamp — often bolus/uplink time).
            for key in ("lastCannulaChange", "LastCannulaChange", "cannulaTimestamp"):
                dt = parse_iso_dt(ext.get(key))
                if dt:
                    return dt
    return None


SITE_CHANGE_EVENT_TYPES = frozenset(
    {
        "site change",
        "pump site change",
        "infusion site change",
        "cannula change",
    }
)


def _treatment_datetime(t: dict[str, Any]) -> datetime | None:
    """Event time of a treatment (``mills``/``date`` ms, else ISO strings)."""
    for key in ("mills", "date"):
        v = t.get(key)
        if isinstance(v, (int, float)):
            return parse_iso_dt(v)
    for key in ("created_at", "timestamp", "dateString"):
        dt = parse_iso_dt(t.get(key))
        if dt:
            return dt
    return None


def _treatment_event_millis(t: dict[str, Any]) -> float:
    m = t.get("mills")
    if isinstance(m, (int, float)):
        return float(m)
    dt = _treatment_datetime(t)
    return dt.timestamp() * 1000.0 if dt else 0.0


def _is_site_change_treatment(t: dict[str, Any]) -> bool:
    et = str(t.get("eventType", "")).strip().lower()
    if et in SITE_CHANGE_EVENT_TYPES:
        return True
    if "site change" in et:
        return True
    return False


def latest_site_change_from_treatments(treatments: list[dict[str, Any]]) -> datetime | None:
    """Return timestamp of the most recent Nightscout treatment that marks a site change."""
    candidates = [t for t in treatments if isinstance(t, dict) and _is_site_change_treatment(t)]
    if not candidates:
        return None
    candidates.sort(key=_treatment_event_millis, reverse=True)
    return _treatment_datetime(candidates[0])


SENSOR_START_EVENT_TYPES = frozenset({"sensor start", "sensor change"})


def _is_sensor_start_treatment(t: dict[str, Any]) -> bool:
    et = str(t.get("eventType", "")).strip().lower()
    return et in SENSOR_START_EVENT_TYPES




def latest_sensor_start_from_treatments(
    treatments: list[dict[str, Any]],
) -> datetime | None:
    """Return timestamp of the most recent Sensor Start / Sensor Change treatment."""
    candidates = [t for t in treatments if isinstance(t, dict) and _is_sensor_start_treatment(t)]
    if not candidates:
        return None
    candidates.sort(key=_treatment_event_millis, reverse=True)
    return _treatment_datetime(candidates[0])


def parse_sensor_timestamp(devicestatus: dict[str, Any]) -> datetime | None:
    pump = devicestatus.get("pump")
    if isinstance(pump, dict):
        ext = pump.get("extended")
        if isinstance(ext, dict):
            for key in ("sensorAge", "SensorAge"):
                raw = ext.get(key)
                if isinstance(raw, (int, float)) and raw < 1e6:
                    clk = parse_iso_dt(pump.get("clock"))
                    if clk:
                        return clk - timedelta(minutes=float(raw))
            ts = ext.get("sensorStart") or ext.get("SensorStart")
            dt = parse_iso_dt(ts)
            if dt:
                return dt
    return None


def parse_active_profile(profile_payload: Any, status: dict[str, Any]) -> str | None:
    if isinstance(profile_payload, list) and profile_payload:
        latest = max(profile_payload, key=lambda p: float(p.get("mills", 0) or 0))
        name = latest.get("defaultProfile") or latest.get("defaultprofile")
        if isinstance(name, str) and name.strip():
            return name.strip()
    if isinstance(profile_payload, dict):
        name = profile_payload.get("defaultProfile") or profile_payload.get("defaultprofile")
        if isinstance(name, str) and name.strip():
            return name.strip()
    settings = status.get("settings") if isinstance(status.get("settings"), dict) else {}
    name = settings.get("profile") or settings.get("defaultProfile")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def units_mmol(status: dict[str, Any]) -> bool:
    settings = status.get("settings") if isinstance(status.get("settings"), dict) else {}
    u = str(settings.get("units", "")).lower()
    return "mmol" in u


# --- Generic helpers for the extended sensors -------------------------------

PREDICTION_HORIZON_MIN = 60
# Curves oref (AAPS / Trio / OpenAPS) publishes in ``predBGs``. ZT ("zero temp")
# is a what-if curve, not a forecast, so it is left out of min/max.
OREF_PREDICTION_CURVES = ("IOB", "COB", "UAM")


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def to_display_bg(value: Any, mmol: bool, source_mmol: bool = False) -> float | None:
    """Convert a glucose value (mg/dL unless ``source_mmol``) to the display unit."""
    v = _num(value)
    if v is None:
        return None
    if source_mmol and not mmol:
        return round(v * MMOL_CONVERSION, 0)
    if not source_mmol and mmol:
        return round(v / MMOL_CONVERSION, 1)
    return round(v, 1) if mmol else round(v, 0)


def _unit_is_mmol(unit: Any) -> bool:
    return "mmol" in str(unit or "").lower()


def _latest_row(
    rows: list[dict[str, Any]], predicate: Any
) -> dict[str, Any] | None:
    """Newest devicestatus row matching ``predicate`` (uploaders may interleave)."""
    best: dict[str, Any] | None = None
    best_ts = -1.0
    for row in rows:
        if isinstance(row, dict) and predicate(row):
            ts = devicestatus_sort_ts(row)
            if ts > best_ts:
                best, best_ts = row, ts
    return best


def _latest_treatment(
    treatments: list[dict[str, Any]], predicate: Any
) -> dict[str, Any] | None:
    candidates = [t for t in treatments if isinstance(t, dict) and predicate(t)]
    if not candidates:
        return None
    return max(candidates, key=_treatment_event_millis)


def _event_type_is(*names: str) -> Any:
    wanted = {n.lower() for n in names}
    return lambda t: str(t.get("eventType", "")).strip().lower() in wanted


# --- IOB / COB --------------------------------------------------------------


def parse_iob_parts(
    openaps: dict[str, Any] | None, loop: dict[str, Any] | None
) -> tuple[float | None, float | None, float | None]:
    """Return (total, bolus, basal) IOB in units.

    * total: everything still active = bolus IOB + basal IOB. This is the value
      AAPS / Trio / Loop show as "IOB" and Nightscout shows in its IOB pill.
    * basal: *net* insulin from temp basals relative to the scheduled basal
      (oref ``basaliob``). It is negative after a low temp or suspend.
    * bolus: total minus basal (all boluses, including SMBs).
    Loop only publishes the total.
    """
    total: float | None = None
    basal: float | None = None
    if isinstance(openaps, dict):
        total = iob_from_openaps(openaps)
        basal = _num(_get_nested(openaps, "iob", "basaliob"))
    if total is None and isinstance(loop, dict):
        total = _num(_get_nested(loop, "iob", "iob"))
    bolus = None
    if total is not None and basal is not None:
        bolus = round(total - basal, 3)
    return total, bolus, basal


# --- Loop / algorithm -------------------------------------------------------


def _oref_result(openaps: dict[str, Any]) -> dict[str, Any] | None:
    """Most recent of ``suggested`` / ``enacted``."""
    best: dict[str, Any] | None = None
    best_ts = -1.0
    for key in ("suggested", "enacted"):
        r = openaps.get(key)
        if isinstance(r, dict):
            dt = parse_iso_dt(r.get("timestamp") or r.get("deliverAt"))
            ts = dt.timestamp() if dt else 0.0
            if ts > best_ts:
                best, best_ts = r, ts
    return best


def loop_last_run(openaps: dict[str, Any] | None, loop: dict[str, Any] | None) -> datetime | None:
    times: list[datetime] = []
    if isinstance(openaps, dict):
        for key in ("suggested", "enacted"):
            r = openaps.get(key)
            if isinstance(r, dict):
                dt = parse_iso_dt(r.get("timestamp") or r.get("deliverAt"))
                if dt:
                    times.append(dt)
    if isinstance(loop, dict):
        dt = parse_iso_dt(loop.get("timestamp"))
        if dt:
            times.append(dt)
    return max(times) if times else None


def prediction_summary(
    openaps: dict[str, Any] | None,
    loop: dict[str, Any] | None,
    horizon_min: int = PREDICTION_HORIZON_MIN,
) -> dict[str, Any] | None:
    """Min / max forecast (mg/dL) within ``horizon_min`` minutes, 5-minute steps."""
    steps = horizon_min // 5 + 1
    curves: dict[str, list[float]] = {}
    if isinstance(openaps, dict):
        result = _oref_result(openaps) or {}
        pred = result.get("predBGs")
        if isinstance(pred, dict):
            for name in OREF_PREDICTION_CURVES:
                vals = pred.get(name)
                if isinstance(vals, list):
                    nums = [float(v) for v in vals[:steps] if _num(v) is not None]
                    if nums:
                        curves[name] = nums
    if not curves and isinstance(loop, dict):
        vals = _get_nested(loop, "predicted", "values")
        if isinstance(vals, list):
            nums = [float(v) for v in vals[:steps] if _num(v) is not None]
            if nums:
                curves["Loop"] = nums
    if not curves:
        return None
    low_curve, low_vals = min(curves.items(), key=lambda kv: min(kv[1]))
    high_curve, high_vals = max(curves.items(), key=lambda kv: max(kv[1]))
    low = min(low_vals)
    high = max(high_vals)
    return {
        "min": low,
        "min_in_minutes": low_vals.index(low) * 5,
        "min_curve": low_curve,
        "max": high,
        "max_in_minutes": high_vals.index(high) * 5,
        "max_curve": high_curve,
        "curves": sorted(curves),
    }


def eventual_bg(openaps: dict[str, Any] | None, loop: dict[str, Any] | None) -> float | None:
    if isinstance(openaps, dict):
        result = _oref_result(openaps)
        if result:
            v = _num(result.get("eventualBG"))
            if v is not None:
                return v
    if isinstance(loop, dict):
        vals = _get_nested(loop, "predicted", "values")
        if isinstance(vals, list) and vals:
            return _num(vals[-1])
    return None


# --- Basal ------------------------------------------------------------------


def _profile_store(profile_payload: Any) -> tuple[dict[str, Any] | None, str | None]:
    doc: Any = None
    if isinstance(profile_payload, list) and profile_payload:
        doc = max(profile_payload, key=lambda p: float(p.get("mills", 0) or 0))
    elif isinstance(profile_payload, dict):
        doc = profile_payload
    if not isinstance(doc, dict):
        return None, None
    name = doc.get("defaultProfile") or doc.get("defaultprofile")
    store = doc.get("store")
    if isinstance(store, dict) and isinstance(name, str) and isinstance(store.get(name), dict):
        return store[name], doc.get("units") or store[name].get("units")
    return None, None


def _schedule_value(schedule: Any, seconds: int) -> float | None:
    """Value active at ``seconds`` after local midnight in a Nightscout schedule."""
    if not isinstance(schedule, list):
        return None
    current: float | None = None
    best_start = -1
    for slot in schedule:
        if not isinstance(slot, dict):
            continue
        start = slot.get("timeAsSeconds")
        if not isinstance(start, (int, float)):
            t = str(slot.get("time", ""))
            try:
                hh, mm = t.split(":")[:2]
                start = int(hh) * 3600 + int(mm) * 60
            except ValueError:
                continue
        if best_start < start <= seconds:
            v = _num(slot.get("value"))
            if v is not None:
                current, best_start = v, int(start)
    return current


def profile_now(profile_payload: Any, now: datetime) -> dict[str, Any]:
    """Scheduled values from the active Nightscout profile at ``now``."""
    store, units = _profile_store(profile_payload)
    if not store:
        return {}
    tz_name = store.get("timezone")
    try:
        local = now.astimezone(ZoneInfo(tz_name)) if tz_name else now
    except (ZoneInfoNotFoundError, ValueError):
        local = now
    secs = local.hour * 3600 + local.minute * 60 + local.second
    return {
        "basal": _schedule_value(store.get("basal"), secs),
        "isf": _schedule_value(store.get("sens"), secs),
        "carb_ratio": _schedule_value(store.get("carbratio"), secs),
        "target_low": _schedule_value(store.get("target_low"), secs),
        "target_high": _schedule_value(store.get("target_high"), secs),
        "dia": _num(store.get("dia")),
        "units_mmol": _unit_is_mmol(store.get("units") or units),
    }


def temp_basal_now(
    pump: dict[str, Any] | None,
    openaps: dict[str, Any] | None,
    loop: dict[str, Any] | None,
    treatments: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any] | None:
    """Active temp basal: ``{"rate": U/h, "remaining": min, "source": ...}``.

    Returns ``{"rate": None, "remaining": 0}`` when we know no temp is running.
    """
    ext = pump.get("extended") if isinstance(pump, dict) else None
    if isinstance(ext, dict) and ("BaseBasalRate" in ext or "TempBasalAbsoluteRate" in ext):
        rate = _num(ext.get("TempBasalAbsoluteRate"))
        rem = _num(ext.get("TempBasalRemaining"))
        if rate is None:
            return {"rate": None, "remaining": 0, "source": "pump"}
        return {"rate": rate, "remaining": rem, "source": "pump"}

    candidates: list[tuple[datetime, float | None, float | None, str]] = []
    t = _latest_treatment(treatments, _event_type_is("Temp Basal"))
    if t:
        dt = _treatment_datetime(t)
        rate = _num(t.get("absolute"))
        if rate is None:
            rate = _num(t.get("rate"))
        if dt:
            candidates.append((dt, rate, _num(t.get("duration")), "treatments"))
    for name, src in (("enacted", openaps), ("enacted", loop)):
        r = src.get(name) if isinstance(src, dict) else None
        if isinstance(r, dict):
            dt = parse_iso_dt(r.get("timestamp"))
            rate = _num(r.get("rate"))
            if dt and rate is not None:
                candidates.append((dt, rate, _num(r.get("duration")), "loop"))
    if not candidates:
        return None
    start, rate, duration, source = max(candidates, key=lambda c: c[0])
    if duration is None or rate is None:
        return None
    remaining = duration - (now - start).total_seconds() / 60.0
    if remaining <= 0:
        return {"rate": None, "remaining": 0, "source": source}
    return {"rate": rate, "remaining": round(remaining), "source": source}


# --- Treatments -------------------------------------------------------------


def latest_event_time(treatments: list[dict[str, Any]], *event_types: str) -> datetime | None:
    t = _latest_treatment(treatments, _event_type_is(*event_types))
    return _treatment_datetime(t) if t else None


def last_bolus(treatments: list[dict[str, Any]]) -> dict[str, Any] | None:
    t = _latest_treatment(treatments, lambda x: (_num(x.get("insulin")) or 0) > 0)
    if not t:
        return None
    return {
        "amount": _num(t.get("insulin")),
        "at": _treatment_datetime(t),
        "event_type": t.get("eventType"),
        "bolus_type": t.get("type"),
    }


def last_carbs(treatments: list[dict[str, Any]]) -> dict[str, Any] | None:
    t = _latest_treatment(treatments, lambda x: (_num(x.get("carbs")) or 0) > 0)
    if not t:
        return None
    return {
        "amount": _num(t.get("carbs")),
        "at": _treatment_datetime(t),
        "event_type": t.get("eventType"),
    }


def active_temp_target(
    treatments: list[dict[str, Any]], now: datetime, mmol: bool
) -> dict[str, Any] | None:
    """Running temporary target (duration 0 = cancel), or None."""
    t = _latest_treatment(treatments, _event_type_is("Temporary Target"))
    if not t:
        return None
    start = _treatment_datetime(t)
    duration = _num(t.get("duration")) or 0
    if not start or duration <= 0:
        return None
    end = start + timedelta(minutes=duration)
    if now >= end:
        return None
    src_mmol = _unit_is_mmol(t.get("units"))
    bottom = to_display_bg(t.get("targetBottom"), mmol, src_mmol)
    top = to_display_bg(t.get("targetTop"), mmol, src_mmol)
    if bottom is None and top is None:
        return None
    value = top if bottom is None else bottom if top is None else (bottom + top) / 2
    return {
        "value": round(value, 1) if mmol else round(value, 0),
        "target_bottom": bottom,
        "target_top": top,
        "reason": t.get("reason"),
        "started_at": start,
        "ends_at": end,
    }


def last_announcement(treatments: list[dict[str, Any]]) -> dict[str, Any] | None:
    t = _latest_treatment(treatments, _event_type_is("Announcement"))
    if not t:
        return None
    notes = str(t.get("notes") or "").strip()
    return {"text": notes[:255] or None, "at": _treatment_datetime(t), "entered_by": t.get("enteredBy")}


# --- Result -----------------------------------------------------------------


@dataclass
class NightscoutData:
    """Normalized Nightscout data for sensors."""

    glucose: float | None
    glucose_unit: str
    raw_mgdl: float | None
    delta: float | None
    direction: str | None
    iob: float | None
    cob: float | None
    last_reading_at: datetime | None
    active_profile: str | None
    reservoir: float | None
    pump_battery_percent: float | None
    cannula_changed_at: datetime | None
    sensor_started_at: datetime | None
    nightscout_version: str | None
    # Extended values. ``values`` holds sensor key -> state, ``attributes`` holds
    # sensor key -> extra state attributes. Glucose-valued entries are already in
    # ``glucose_unit``.
    values: dict[str, Any] = field(default_factory=dict)
    attributes: dict[str, dict[str, Any]] = field(default_factory=dict)


def parse_nightscout_payload(
    status: dict[str, Any],
    entries_list: list[dict[str, Any]],
    ds_list: list[dict[str, Any]],
    profile_raw: Any,
    treatments_list: list[dict[str, Any]] | None = None,
    now: datetime | None = None,
) -> NightscoutData:
    """Build NightscoutData from raw API JSON."""
    treatments_list = treatments_list if treatments_list is not None else []
    now = now or datetime.now(tz=UTC)
    mmol = units_mmol(status)
    sgv_entries = first_sgv_entries(entries_list)
    values: dict[str, Any] = {}
    attrs: dict[str, dict[str, Any]] = {}

    raw_mgdl: float | None = None
    glucose: float | None = None
    delta: float | None = None
    direction: str | None = None
    last_reading_at: datetime | None = None

    if sgv_entries:
        latest = sgv_entries[0]
        sgv = latest.get("sgv")
        if isinstance(sgv, (int, float)):
            raw_mgdl = float(sgv)
            glucose = raw_mgdl / MMOL_CONVERSION if mmol else raw_mgdl
            if mmol:
                glucose = round(glucose, 1)
            else:
                glucose = round(glucose, 0)
        direction = latest.get("direction") if isinstance(latest.get("direction"), str) else None
        d = latest.get("delta")
        if isinstance(d, (int, float)):
            delta = float(d)
            if mmol:
                delta = round(delta / MMOL_CONVERSION, 2)
        last_reading_at = entry_timestamp(latest)

        if delta is None and len(sgv_entries) >= 2:
            prev = sgv_entries[1]
            ps = prev.get("sgv")
            if isinstance(ps, (int, float)) and raw_mgdl is not None:
                delta_raw = raw_mgdl - float(ps)
                delta = delta_raw / MMOL_CONVERSION if mmol else delta_raw
                if mmol:
                    delta = round(delta, 2)
                else:
                    delta = round(delta, 1)

        values["trend"] = direction
        dev = latest.get("device")
        values["cgm_device"] = dev.strip() if isinstance(dev, str) and dev.strip() else None

    # Devicestatus: different uploaders post interleaved rows, so take the newest
    # row that carries each kind of data.
    ds_rows = [r for r in ds_list if isinstance(r, dict)]
    loop_row = _latest_row(
        ds_rows, lambda r: isinstance(r.get("openaps"), dict) or isinstance(r.get("loop"), dict)
    )
    pump_row = _latest_row(ds_rows, lambda r: isinstance(r.get("pump"), dict))
    uploader_row = _latest_row(ds_rows, lambda r: parse_uploader_battery(r) is not None)
    ds_row = latest_devicestatus_payload(ds_rows)

    openaps = loop_row.get("openaps") if loop_row else None
    openaps = openaps if isinstance(openaps, dict) else None
    loop = loop_row.get("loop") if loop_row else None
    loop = loop if isinstance(loop, dict) else None
    pump = pump_row.get("pump") if pump_row else None
    pump = pump if isinstance(pump, dict) else None

    iob_val, iob_bolus, iob_basal = parse_iob_parts(openaps, loop)
    values["iob_bolus"] = iob_bolus
    values["iob_basal"] = iob_basal
    cob_val: float | None = cob_from_openaps(openaps) if openaps else None
    if cob_val is None and loop:
        cob_val = _num(_get_nested(loop, "cob", "cob"))

    reservoir = parse_reservoir(pump_row) if pump_row else None
    pump_batt = parse_pump_battery_percent(pump_row) if pump_row else None

    if uploader_row:
        values["uploader_battery"] = parse_uploader_battery(uploader_row)
        up_attrs: dict[str, Any] = {}
        if isinstance(uploader_row.get("isCharging"), bool):
            up_attrs["charging"] = uploader_row["isCharging"]
        if isinstance(uploader_row.get("device"), str):
            up_attrs["device"] = uploader_row["device"]
        if isinstance(uploader_row.get("app"), str):
            up_attrs["app"] = uploader_row["app"]
        attrs["uploader_battery"] = up_attrs

    if pump:
        st = pump.get("status")
        if isinstance(st, dict) and isinstance(st.get("status"), str):
            values["pump_status"] = st["status"]
        elif isinstance(st, str):
            values["pump_status"] = st

    # Loop / algorithm
    last_run = loop_last_run(openaps, loop)
    values["loop_last_run"] = last_run
    result = _oref_result(openaps) if openaps else None
    if result:
        run_attrs: dict[str, Any] = {}
        for src, dst in (("algorithm", "algorithm"), ("reason", "reason")):
            if isinstance(result.get(src), str):
                run_attrs[dst] = result[src][:1000]
        attrs["loop_last_run"] = run_attrs
        values["insulin_required"] = _num(result.get("insulinReq"))
        values["sensitivity_ratio"] = _num(result.get("sensitivityRatio"))
        values["algorithm_target"] = to_display_bg(result.get("targetBG"), mmol)
        isf = _num(result.get("variable_sens"))
        if isf is None:
            isf = _num(result.get("ISF"))
        values["algorithm_isf"] = to_display_bg(isf, mmol)
    elif loop and isinstance(loop.get("failureReason"), str):
        attrs["loop_last_run"] = {"reason": loop["failureReason"][:1000]}

    values["eventual_bg"] = to_display_bg(eventual_bg(openaps, loop), mmol)
    pred = prediction_summary(openaps, loop)
    if pred:
        values["predicted_min"] = to_display_bg(pred["min"], mmol)
        values["predicted_max"] = to_display_bg(pred["max"], mmol)
        attrs["predicted_min"] = {
            "in_minutes": pred["min_in_minutes"],
            "curve": pred["min_curve"],
            "horizon_minutes": PREDICTION_HORIZON_MIN,
            "curves": pred["curves"],
        }
        attrs["predicted_max"] = {
            "in_minutes": pred["max_in_minutes"],
            "curve": pred["max_curve"],
            "horizon_minutes": PREDICTION_HORIZON_MIN,
            "curves": pred["curves"],
        }

    # Profile (scheduled values right now)
    prof = profile_now(profile_raw, now)
    if prof:
        p_mmol = prof["units_mmol"]
        values["profile_isf"] = to_display_bg(prof["isf"], mmol, p_mmol)
        values["profile_carb_ratio"] = prof["carb_ratio"]
        values["profile_target_low"] = to_display_bg(prof["target_low"], mmol, p_mmol)
        values["profile_target_high"] = to_display_bg(prof["target_high"], mmol, p_mmol)
        values["profile_dia"] = prof["dia"]

    # Basal
    scheduled = None
    ext = pump.get("extended") if pump else None
    if isinstance(ext, dict):
        scheduled = _num(ext.get("BaseBasalRate"))
    if scheduled is None and prof:
        scheduled = prof["basal"]
    values["basal_scheduled"] = scheduled
    temp = temp_basal_now(pump, openaps, loop, treatments_list, now)
    if temp is not None:
        values["temp_basal_remaining"] = temp["remaining"]
        current = temp["rate"] if temp["rate"] is not None else scheduled
        values["basal_current"] = current
        attrs["basal_current"] = {
            "temp_basal_active": temp["rate"] is not None,
            "source": temp["source"],
        }
    elif scheduled is not None:
        values["basal_current"] = scheduled

    # Treatments
    values["insulin_changed"] = latest_event_time(treatments_list, "Insulin Change")
    values["pump_battery_changed"] = latest_event_time(treatments_list, "Pump Battery Change")
    bolus = last_bolus(treatments_list)
    if bolus:
        values["last_bolus"] = bolus["amount"]
        values["last_bolus_at"] = bolus["at"]
        attrs["last_bolus"] = {
            k: v for k, v in (("event_type", bolus["event_type"]), ("bolus_type", bolus["bolus_type"]), ("at", bolus["at"])) if v is not None
        }
    carbs = last_carbs(treatments_list)
    if carbs:
        values["last_carbs"] = carbs["amount"]
        values["last_carbs_at"] = carbs["at"]
        attrs["last_carbs"] = {
            k: v for k, v in (("event_type", carbs["event_type"]), ("at", carbs["at"])) if v is not None
        }
    tt = active_temp_target(treatments_list, now, mmol)
    values["temp_target"] = tt["value"] if tt else None
    attrs["temp_target"] = (
        {"active": True, **{k: v for k, v in tt.items() if k != "value"}} if tt else {"active": False}
    )
    ann = last_announcement(treatments_list)
    if ann:
        values["last_announcement"] = ann["text"]
        attrs["last_announcement"] = {k: v for k, v in (("at", ann["at"]), ("entered_by", ann["entered_by"])) if v is not None}

    # Nightscout alarm thresholds (always stored in mg/dL)
    settings = status.get("settings") if isinstance(status.get("settings"), dict) else {}
    thresholds = settings.get("thresholds") if isinstance(settings.get("thresholds"), dict) else {}
    for src, key in (
        ("bgLow", "threshold_low"),
        ("bgTargetBottom", "threshold_target_low"),
        ("bgTargetTop", "threshold_target_high"),
        ("bgHigh", "threshold_high"),
    ):
        values[key] = to_display_bg(thresholds.get(src), mmol)

    # Existing cannula / sensor logic: treatments first, devicestatus fallback.
    cannula_at: datetime | None = latest_site_change_from_treatments(treatments_list)
    sensor_at: datetime | None = latest_sensor_start_from_treatments(treatments_list)
    if isinstance(ds_row, dict):
        cannula_at = cannula_at or parse_cannula_timestamp(pump_row or ds_row)
        sensor_at = sensor_at or parse_sensor_timestamp(pump_row or ds_row)

    profile_name = parse_active_profile(profile_raw, status)
    version = status.get("version") if isinstance(status.get("version"), str) else None

    return NightscoutData(
        glucose=glucose,
        glucose_unit="mmol/L" if mmol else "mg/dL",
        raw_mgdl=raw_mgdl,
        delta=delta,
        direction=direction,
        iob=iob_val,
        cob=cob_val,
        last_reading_at=last_reading_at,
        active_profile=profile_name,
        reservoir=reservoir,
        pump_battery_percent=pump_batt,
        cannula_changed_at=cannula_at,
        sensor_started_at=sensor_at,
        nightscout_version=version,
        values=values,
        attributes=attrs,
    )
