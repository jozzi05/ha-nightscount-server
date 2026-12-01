"""Data update coordinator for Nightscout."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import aiohttp
from aiohttp import ClientTimeout
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .parsers import NightscoutData, parse_nightscout_payload

_LOGGER = logging.getLogger(__name__)

# Site changes happen every ~3 days, CGM sensors every 10-15 days. Nightscout v1
# applies a short default date window when none is given, and a plain
# ``count=N`` is filled by SMBs / temp basals, so each query targets what it needs.
TREATMENT_LOOKBACK = timedelta(days=30)
RECENT_LOOKBACK = timedelta(days=2)
CHANGE_EVENT_TYPES = (
    "Site Change",
    "Sensor Start",
    "Sensor Change",
    "Insulin Change",
    "Pump Battery Change",
)


def _iso(dt) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def treatment_queries(now) -> dict[str, str]:
    """Treatment query paths, keyed by purpose. All are small (``count`` 1..100)."""
    since_long = _iso(now - TREATMENT_LOOKBACK)
    since_recent = _iso(now - RECENT_LOOKBACK)

    def path(params: list[tuple[str, str]]) -> str:
        return f"/api/v1/treatments.json?{urlencode(params)}"

    changes = [("find[eventType][$in][]", et) for et in CHANGE_EVENT_TYPES]
    return {
        # Latest of each change type; ~1 row per type per change, 30 days fits in 100.
        "changes": path(changes + [("find[created_at][$gte]", since_long), ("count", "100")]),
        "temp_target": path(
            [("find[eventType]", "Temporary Target"), ("find[created_at][$gte]", since_recent), ("count", "1")]
        ),
        "temp_basal": path(
            [("find[eventType]", "Temp Basal"), ("find[created_at][$gte]", since_recent), ("count", "1")]
        ),
        "announcement": path(
            [("find[eventType]", "Announcement"), ("find[created_at][$gte]", since_long), ("count", "1")]
        ),
        "bolus": path(
            [("find[insulin][$gt]", "0"), ("find[created_at][$gte]", since_long), ("count", "1")]
        ),
        "carbs": path(
            [("find[carbs][$gt]", "0"), ("find[created_at][$gte]", since_long), ("count", "1")]
        ),
    }


class NightscoutCoordinator(DataUpdateCoordinator[NightscoutData]):
    """Fetch Nightscout REST API."""

    def __init__(
        self,
        hass,
        *,
        url: str,
        api_secret: str | None,
        update_interval,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=update_interval,
        )
        self._url = url.rstrip("/")
        self._api_secret = (api_secret or "").strip() or None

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

    async def _async_update_data(self) -> NightscoutData:
        session = async_get_clientsession(self.hass)

        try:
            status = await self._async_fetch_json(session, "/api/v1/status.json")
        except UpdateFailed:
            raise
        except Exception as err:
            raise UpdateFailed(str(err)) from err

        try:
            entries_raw = await self._async_fetch_json(session, "/api/v1/entries.json?count=48")
        except UpdateFailed:
            raise
        except Exception as err:
            raise UpdateFailed(str(err)) from err

        try:
            ds_raw = await self._async_fetch_json(session, "/api/v1/devicestatus.json?count=48")
        except UpdateFailed:
            raise
        except Exception as err:
            raise UpdateFailed(str(err)) from err

        try:
            profile_raw = await self._async_fetch_json(session, "/api/v1/profile.json")
        except UpdateFailed:
            raise
        except Exception as err:
            raise UpdateFailed(str(err)) from err

        if not isinstance(status, dict):
            status = {}
        entries_list = entries_raw if isinstance(entries_raw, list) else []
        ds_list = ds_raw if isinstance(ds_raw, list) else []

        now = dt_util.utcnow()
        queries = treatment_queries(now)
        results = await asyncio.gather(
            *(self._async_fetch_json(session, q) for q in queries.values()),
            return_exceptions=True,
        )
        treatments_list: list = []
        for name, res in zip(queries, results):
            if isinstance(res, UpdateFailed):
                if (res.args[0] if res.args else "") == "authentication_failed":
                    raise res
                _LOGGER.debug("Nightscout treatments (%s) skipped: %s", name, res)
            elif isinstance(res, BaseException):
                _LOGGER.debug("Nightscout treatments (%s) skipped: %s", name, res)
            elif isinstance(res, list):
                treatments_list.extend(t for t in res if isinstance(t, dict))

        return parse_nightscout_payload(
            status, entries_list, ds_list, profile_raw, treatments_list, now
        )
