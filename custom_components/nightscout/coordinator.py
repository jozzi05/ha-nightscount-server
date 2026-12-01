"""Data update coordinator for Nightscout."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import aiohttp
from aiohttp import ClientTimeout
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DEFAULT_DETAILS_INTERVAL, DOMAIN
from .parsers import CHANGE_EVENT_TYPES, NightscoutData, parse_nightscout_payload

_LOGGER = logging.getLogger(__name__)

# Site changes happen every ~3 days, CGM sensors every 10-15 days. Nightscout v1
# applies a short default date window when none is given, and a plain
# ``count=N`` is filled by SMBs / temp basals, so each query targets what it needs.
TREATMENT_LOOKBACK = timedelta(days=30)
RECENT_LOOKBACK = timedelta(days=2)


# Queries for slow-changing data, refreshed every ``details_interval`` instead
# of every poll. The profile is fetched on the same schedule.
SLOW_TREATMENT_QUERIES = frozenset({"changes", "announcement"})
PROFILE_PATH = "/api/v1/profile.json"


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def treatment_queries(now: datetime) -> dict[str, str]:
    """Treatment query paths, keyed by purpose. All are small (``count`` 1..100)."""
    since_long = _iso(now - TREATMENT_LOOKBACK)
    since_recent = _iso(now - RECENT_LOOKBACK)

    def path(*params: tuple[str, str], since: str, count: int = 1) -> str:
        query = [*params, ("find[created_at][$gte]", since), ("count", str(count))]
        return f"/api/v1/treatments.json?{urlencode(query)}"

    changes = [("find[eventType][$in][]", et) for et in CHANGE_EVENT_TYPES]
    return {
        # Latest of each change type; ~1 row per type per change, 30 days fits in 100.
        "changes": path(*changes, since=since_long, count=100),
        "temp_target": path(("find[eventType]", "Temporary Target"), since=since_recent),
        "temp_basal": path(("find[eventType]", "Temp Basal"), since=since_recent),
        "announcement": path(("find[eventType]", "Announcement"), since=since_long),
        "bolus": path(("find[insulin][$gt]", "0"), since=since_long),
        "carbs": path(("find[carbs][$gt]", "0"), since=since_long),
    }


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
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self._url = url.rstrip("/")
        self._api_secret = (api_secret or "").strip() or None
        # Last good result per treatment query, so one failed query does not
        # make its sensors flap to unavailable for a poll.
        self._treatment_cache: dict[str, list[dict[str, Any]]] = {}
        self._details_interval = details_interval
        # Last successful fetch per slow query (and the profile).
        self._fetched_at: dict[str, datetime] = {}
        self._profile: Any = None

    @property
    def base_url(self) -> str:
        """Configured Nightscout base URL."""
        return self._url

    def _headers(self) -> dict[str, str]:
        if not self._api_secret:
            return {}
        return {"api-secret": self._api_secret}

    async def _async_fetch_json(self, session: aiohttp.ClientSession, path: str) -> Any:
        url = f"{self._url}{path}"
        timeout = ClientTimeout(total=30)
        try:
            async with session.get(url, headers=self._headers(), timeout=timeout) as resp:
                if resp.status == 401 or resp.status == 403:
                    raise UpdateFailed("authentication_failed")
                if resp.status >= 400:
                    raise UpdateFailed(f"http_{resp.status}")
                return await resp.json()
        except aiohttp.ClientError as err:
            raise UpdateFailed(f"cannot_connect: {err}") from err
        except TimeoutError as err:
            raise UpdateFailed(f"timeout: {err}") from err

    async def _async_fetch_required(self, session: aiohttp.ClientSession, path: str) -> Any:
        """Fetch a required endpoint; any failure fails the whole update."""
        try:
            return await self._async_fetch_json(session, path)
        except UpdateFailed:
            raise
        except Exception as err:
            raise UpdateFailed(str(err)) from err

    def _due(self, name: str, now: datetime) -> bool:
        """Whether slow data ``name`` should be fetched again."""
        last = self._fetched_at.get(name)
        return last is None or now - last >= self._details_interval

    async def _async_fetch_treatments(
        self, session: aiohttp.ClientSession, now: datetime
    ) -> list[dict[str, Any]]:
        """Run the due treatment queries in parallel; optional except for auth.

        Slow queries run every ``details_interval``; a failed one is retried
        on the next poll and its last good result is used meanwhile.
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
                if isinstance(res, UpdateFailed) and res.args[:1] == ("authentication_failed",):
                    raise res
                _LOGGER.debug(
                    "Nightscout treatments (%s) failed, keeping last result: %s", name, res
                )
            elif isinstance(res, list):
                self._treatment_cache[name] = [t for t in res if isinstance(t, dict)]
                if name in SLOW_TREATMENT_QUERIES:
                    self._fetched_at[name] = now
        return [t for rows in self._treatment_cache.values() for t in rows]

    async def _async_update_data(self) -> NightscoutData:
        session = async_get_clientsession(self.hass)
        now = dt_util.utcnow()
        status = await self._async_fetch_required(session, "/api/v1/status.json")
        entries_raw = await self._async_fetch_required(session, "/api/v1/entries.json?count=48")
        ds_raw = await self._async_fetch_required(session, "/api/v1/devicestatus.json?count=48")
        if self._profile is None or self._due("profile", now):
            self._profile = await self._async_fetch_required(session, PROFILE_PATH)
            self._fetched_at["profile"] = now
        profile_raw = self._profile

        if not isinstance(status, dict):
            status = {}
        entries_list = entries_raw if isinstance(entries_raw, list) else []
        ds_list = ds_raw if isinstance(ds_raw, list) else []

        treatments_list = await self._async_fetch_treatments(session, now)

        # Parsing resolves the profile timezone (tzdata file I/O), so keep it
        # off the event loop.
        return await self.hass.async_add_executor_job(
            parse_nightscout_payload,
            status,
            entries_list,
            ds_list,
            profile_raw,
            treatments_list,
            now,
        )
