"""Data update coordinator for Nightscout."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

import aiohttp
from aiohttp import ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .auth import auth_header_candidates
from .const import DEFAULT_DETAILS_INTERVAL, DOMAIN
from .parsers import (
    CHANGE_EVENT_TYPES,
    MAX_FUTURE_SKEW,
    OVERRIDE_EVENT_TYPES,
    PROFILE_SWITCH_EVENT_TYPES,
    TEMP_TARGET_EVENT_TYPES,
    NightscoutData,
    devicestatus_sort_ts,
    parse_nightscout_payload,
)

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

# Nightscout v1 applies a short default date window when none is given, and a
# plain ``count=N`` is filled by SMBs / temp basals, so each query targets what
# it needs. 90 days covers long-life pump batteries.
TREATMENT_LOOKBACK = timedelta(days=90)
RECENT_LOOKBACK = timedelta(days=2)
PROFILE_SWITCH_LOOKBACK = timedelta(days=365)


def _change_query_name(event_type: str) -> str:
    return "change_" + event_type.lower().replace(" ", "_")


# One query per change type (count=1): a combined query with a cap can lose a
# rare type (pump battery) behind duplicate uploads of a frequent one.
CHANGE_QUERIES = {_change_query_name(et): et for et in CHANGE_EVENT_TYPES}
# Slow-changing data, refreshed every ``details_interval`` instead of every poll.
SLOW_TREATMENT_QUERIES = frozenset({*CHANGE_QUERIES, "announcement", "profile_switch"})
STATUS_PATH = "/api/v1/status.json"
PROFILE_PATH = "/api/v1/profile.json"
ENTRIES_PATH = "/api/v1/entries.json?count=24"
# Only recent devicestatus is needed for current values; the newest loop / pump
# / uploader rows seen before are remembered between polls (see _remember_rows).
# The window filters on the uploader's created_at, so it is wide enough to
# absorb a phone clock that is behind; ``count`` still caps the payload.
DEVICESTATUS_WINDOW = timedelta(hours=3)
# Only the newest rows matter (current = last 15 minutes) and AAPS rows are
# large, so keep this small: rows seen in earlier polls are remembered.
DEVICESTATUS_COUNT = 12
# A failing slow item is retried after 1, 2, 4... minutes, at most every
# details_interval, instead of on every poll.
RETRY_AFTER = timedelta(minutes=1)


class NightscoutAuthError(UpdateFailed):
    """Nightscout rejected the API secret / token."""


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def treatment_queries(now: datetime) -> dict[str, str]:
    """Treatment query paths, keyed by purpose. All are small (``count`` 1..10)."""
    since_long = _iso(now - TREATMENT_LOOKBACK)
    since_recent = _iso(now - RECENT_LOOKBACK)
    # The parser drops anything later than this too (clock skew allowance).
    until = _iso(now + MAX_FUTURE_SKEW)

    def path(*params: tuple[str, str], since: str, count: int = 1) -> str:
        query = [
            *params,
            ("find[created_at][$gte]", since),
            ("find[created_at][$lte]", until),
            ("count", str(count)),
        ]
        return f"/api/v1/treatments.json?{urlencode(query)}"

    def event_types(names: tuple[str, ...]) -> list[tuple[str, str]]:
        return [("find[eventType][$in][]", name) for name in names]

    changes = {
        name: path(("find[eventType]", event_type), since=since_long)
        for name, event_type in CHANGE_QUERIES.items()
    }
    return {
        **changes,
        "temp_target": path(*event_types(TEMP_TARGET_EVENT_TYPES), since=since_recent),
        # Separate from temporary targets, so a newer target cannot hide a
        # running (possibly indefinite, so long-lived) override.
        "override": path(*event_types(OVERRIDE_EVENT_TYPES), since=since_long, count=3),
        "temp_basal": path(("find[eventType]", "Temp Basal"), since=since_recent),
        "announcement": path(("find[eventType]", "Announcement"), since=since_long),
        "bolus": path(("find[insulin][$gt]", "0"), since=since_long),
        "carbs": path(("find[carbs][$gt]", "0"), since=since_long),
        # A few, so an expired temporary switch can fall back to a permanent one.
        "profile_switch": path(
            *event_types(PROFILE_SWITCH_EVENT_TYPES),
            since=_iso(now - PROFILE_SWITCH_LOOKBACK),
            count=10,
        ),
    }


def devicestatus_path(now: datetime, *, seed: bool) -> str:
    """Recent devicestatus; the first poll fetches the newest rows without a
    date filter (Nightscout may still apply its default date window)."""
    query: list[tuple[str, str]] = [("count", str(DEVICESTATUS_COUNT))]
    if not seed:
        query.insert(0, ("find[created_at][$gte]", _iso(now - DEVICESTATUS_WINDOW)))
    return f"/api/v1/devicestatus.json?{urlencode(query)}"


def _newest(rows: list[dict[str, Any]], key: str) -> dict[str, Any] | None:
    matching = [r for r in rows if isinstance(r.get(key), dict) and r[key]]
    return max(matching, key=devicestatus_sort_ts, default=None)


class NightscoutCoordinator(DataUpdateCoordinator[NightscoutData]):
    """Fetch Nightscout REST API."""

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        url: str,
        api_secret: str | None,
        update_interval: timedelta,
        details_interval: timedelta = timedelta(minutes=DEFAULT_DETAILS_INTERVAL),
        config_entry: ConfigEntry | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=config_entry,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self._url = url.rstrip("/")
        self._api_secret = (api_secret or "").strip() or None
        self._details_interval = details_interval
        # Last good result per treatment query, so one failed query does not
        # make its sensors flap to unavailable for a poll.
        self._treatment_cache: dict[str, list[dict[str, Any]]] = {}
        # Last successful fetch per slow item (treatment queries, profile, status).
        self._fetched_at: dict[str, datetime] = {}
        self._failing: set[str] = set()
        self._retry_at: dict[str, datetime] = {}
        self._retries: dict[str, int] = {}
        self._auth_candidates = auth_header_candidates(api_secret)
        self._auth_index = 0
        self._profile: object = None
        self._status: dict[str, Any] | None = None
        self._seeded = False
        # Newest loop / pump / uploader rows seen so far: keeps "loop last ran"
        # known after the phone goes quiet, while only recent rows are fetched.
        self._remembered_rows: list[dict[str, Any]] = []

    @property
    def base_url(self) -> str:
        """Configured Nightscout base URL."""
        return self._url

    def _headers(self) -> dict[str, str]:
        return self._auth_candidates[self._auth_index]

    async def _async_fetch_json(self, session: aiohttp.ClientSession, path: str) -> Any:
        url = f"{self._url}{path}"
        timeout = ClientTimeout(total=30)
        index = self._auth_index
        try:
            async with session.get(
                url, headers=self._auth_candidates[index], timeout=timeout
            ) as resp:
                if resp.status in (401, 403):
                    # A secret that looks like a token / hash: try it hashed.
                    if index == self._auth_index and index + 1 < len(self._auth_candidates):
                        self._auth_index += 1
                    if self._auth_index != index:
                        return await self._async_fetch_json(session, path)
                    raise NightscoutAuthError("authentication_failed")
                if resp.status >= 400:
                    raise UpdateFailed(f"http_{resp.status}")
                return await resp.json()
        except aiohttp.ClientError as err:
            raise UpdateFailed(f"cannot_connect: {type(err).__name__}") from err
        except TimeoutError as err:
            raise UpdateFailed("timeout") from err

    async def _async_fetch_required(self, session: aiohttp.ClientSession, path: str) -> Any:
        """Fetch a required endpoint; any failure fails the whole update."""
        try:
            return await self._async_fetch_json(session, path)
        except UpdateFailed:
            raise
        except Exception as err:
            raise UpdateFailed(f"unexpected: {type(err).__name__}") from err

    def _due(self, name: str, now: datetime) -> bool:
        """Whether slow data ``name`` should be fetched again."""
        if name in self._retry_at:
            return now >= self._retry_at[name]
        last = self._fetched_at.get(name)
        return last is None or now - last >= self._details_interval

    def _schedule_retry(self, name: str, now: datetime) -> None:
        """Back off a failing slow item: 1, 2, 4... minutes, capped."""
        tries = self._retries.get(name, 0)
        self._retries[name] = tries + 1
        self._retry_at[name] = now + min(RETRY_AFTER * 2**tries, self._details_interval)

    def _clear_retry(self, name: str) -> None:
        self._retry_at.pop(name, None)
        self._retries.pop(name, None)

    def _record_failure(self, name: str, err: Exception) -> None:
        # First failure of a query at WARNING, repeats at DEBUG.
        level = logging.DEBUG if name in self._failing else logging.WARNING
        self._failing.add(name)
        _LOGGER.log(level, "Nightscout %s failed, keeping last result: %s", name, err)

    def _record_success(self, name: str, now: datetime, *, slow: bool) -> None:
        if name in self._failing:
            self._failing.discard(name)
            _LOGGER.info("Nightscout %s works again", name)
        if slow:
            self._fetched_at[name] = now
            self._clear_retry(name)

    async def _async_fetch_treatments(
        self, session: aiohttp.ClientSession, now: datetime
    ) -> list[dict[str, Any]]:
        """Run the due treatment queries in parallel; optional except for auth.

        Slow queries run every ``details_interval``; a failed one is retried
        with backoff (``_schedule_retry``) and its last good result is used
        meanwhile.
        """
        queries = {
            name: path
            for name, path in treatment_queries(now).items()
            if name not in SLOW_TREATMENT_QUERIES or self._due(name, now)
        }
        results = await asyncio.gather(
            *(self._async_fetch_json(session, q) for q in queries.values()),
            return_exceptions=True,
        )
        for name, res in zip(queries, results, strict=True):
            if isinstance(res, BaseException):
                # Never swallow cancellation / interpreter exits.
                if not isinstance(res, Exception):
                    raise res
                # Bad credentials must fail the update, not hide as "no data".
                if isinstance(res, NightscoutAuthError):
                    raise res
                self._record_failure(f"treatments ({name})", res)
            elif isinstance(res, list):
                self._treatment_cache[name] = [t for t in res if isinstance(t, dict)]
                if name in SLOW_TREATMENT_QUERIES:
                    self._fetched_at[name] = now
                    self._clear_retry(name)
                self._record_success(f"treatments ({name})", now, slow=False)
                continue
            else:
                # An error object or null: keep the last result and retry.
                self._record_failure(f"treatments ({name})", UpdateFailed("unexpected_payload"))
            if name in SLOW_TREATMENT_QUERIES:
                self._schedule_retry(name, now)
        return [t for rows in self._treatment_cache.values() for t in rows]

    async def _async_fetch_profile(self, session: aiohttp.ClientSession, now: datetime) -> None:
        """Profile on the slow schedule; a failure keeps the cached profile."""
        if self._profile is not None and not self._due("profile", now):
            return
        try:
            self._profile = await self._async_fetch_required(session, PROFILE_PATH)
        except UpdateFailed as err:
            if self._profile is None or isinstance(err, NightscoutAuthError):
                raise
            self._record_failure("profile", err)
            self._schedule_retry("profile", now)
        else:
            self._record_success("profile", now, slow=True)

    async def _async_fetch_status(self, session: aiohttp.ClientSession, now: datetime) -> None:
        """Status (units, thresholds, version) on the slow schedule.

        A failure or an unexpected body keeps the cached status, so the glucose
        unit never flips because of one bad response.
        """
        if self._status is not None and not self._due("status", now):
            return
        try:
            raw = await self._async_fetch_required(session, STATUS_PATH)
        except UpdateFailed as err:
            if self._status is None or isinstance(err, NightscoutAuthError):
                raise
            self._record_failure("status", err)
            self._schedule_retry("status", now)
            return
        if isinstance(raw, dict):
            self._status = raw
            self._record_success("status", now, slow=True)
        elif self._status is None:
            raise UpdateFailed("unexpected_status_payload")
        else:
            self._record_failure("status", UpdateFailed("unexpected_payload"))
            self._schedule_retry("status", now)

    def _remember_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Merge fetched rows with the remembered newest loop / pump / uploader rows."""
        merged = [*rows, *self._remembered_rows]
        newest = {
            id(r): r
            for r in (
                _newest(merged, "openaps"),
                _newest(merged, "loop"),
                _newest(merged, "pump"),
                max(
                    (r for r in merged if "uploaderBattery" in r or "uploader" in r),
                    key=devicestatus_sort_ts,
                    default=None,
                ),
            )
            if r is not None
        }
        self._remembered_rows = list(newest.values())
        return merged

    async def _async_update_data(self) -> NightscoutData:
        try:
            return await self._async_update()
        except NightscoutAuthError as err:
            raise ConfigEntryAuthFailed("Nightscout rejected the API secret") from err

    async def _async_update(self) -> NightscoutData:
        session = async_get_clientsession(self.hass)
        now = dt_util.utcnow()
        ds_path = devicestatus_path(now, seed=not self._seeded)

        # Everything in one round trip; each part keeps its own error policy
        # (entries / devicestatus required, status / profile cached, treatments
        # optional except for auth).
        entries_raw, ds_raw, _, _, treatments = await asyncio.gather(
            self._async_fetch_required(session, ENTRIES_PATH),
            self._async_fetch_required(session, ds_path),
            self._async_fetch_status(session, now),
            self._async_fetch_profile(session, now),
            self._async_fetch_treatments(session, now),
        )
        self._seeded = True

        entries = (
            [e for e in entries_raw if isinstance(e, dict)] if isinstance(entries_raw, list) else []
        )
        ds_rows = [r for r in ds_raw if isinstance(r, dict)] if isinstance(ds_raw, list) else []
        ds_list = self._remember_rows(ds_rows)

        # Parsing resolves the profile timezone (tzdata file I/O), so keep it
        # off the event loop.
        return await self.hass.async_add_executor_job(
            _parse,
            self._status or {},
            entries,
            ds_list,
            self._profile,
            treatments,
            now,
            dt_util.get_default_time_zone(),
        )

    def diagnostics(self) -> dict[str, Any]:
        """Coordinator state for the diagnostics download (no URLs or secrets)."""
        return {
            "last_update_success": self.last_update_success,
            "last_error": type(self.last_exception).__name__ if self.last_exception else None,
            "details_interval_minutes": self._details_interval.total_seconds() / 60,
            "fetched_at": {k: v.isoformat() for k, v in sorted(self._fetched_at.items())},
            "failing": sorted(self._failing),
            "cached_treatment_rows": {k: len(v) for k, v in sorted(self._treatment_cache.items())},
            "remembered_status_rows": len(self._remembered_rows),
        }


def _parse(
    status: dict[str, Any],
    entries: list[dict[str, Any]],
    ds_list: list[dict[str, Any]],
    profile: object,
    treatments: list[dict[str, Any]],
    now: datetime,
    default_tz: tzinfo,
) -> NightscoutData:
    return parse_nightscout_payload(
        status, entries, ds_list, profile, treatments, now, default_tz=default_tz
    )
