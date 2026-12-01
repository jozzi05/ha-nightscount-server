"""Coordinator: treatment queries, slow-data schedule, failures, auth, cancellation."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip("homeassistant")

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.nightscout.coordinator import (
    SLOW_TREATMENT_QUERIES,
    NightscoutCoordinator,
    treatment_queries,
)
from custom_components.nightscout.parsers import CHANGE_EVENT_TYPES
from tests.payloads import NOW

DETAILS = timedelta(minutes=10)


def _coordinator(hass: HomeAssistant) -> NightscoutCoordinator:
    coord = NightscoutCoordinator(
        hass,
        url="https://ns.example",
        api_secret=None,
        update_interval=timedelta(seconds=60),
        details_interval=DETAILS,
    )
    return coord


def _params(path: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(path).query)


def test_queries_are_bounded_and_cover_every_change_type() -> None:
    queries = treatment_queries(NOW)
    assert set(queries) == {
        "changes",
        "temp_target",
        "temp_basal",
        "announcement",
        "bolus",
        "carbs",
    }
    for path in queries.values():
        params = dict(_params(path))
        assert path.startswith("/api/v1/treatments.json?")
        assert "find[created_at][$gte]" in params  # never rely on Nightscout's default window
        assert int(params["count"]) <= 100
    in_types = [v for k, v in _params(queries["changes"]) if k == "find[eventType][$in][]"]
    assert tuple(in_types) == CHANGE_EVENT_TYPES


class FakeNightscout:
    """Answers treatment queries by name and records which ones were asked."""

    def __init__(self, responses: dict[str, Any]) -> None:
        self.responses = responses
        self.calls: list[str] = []

    def fetcher(self, now: datetime) -> AsyncMock:
        names = {path: name for name, path in treatment_queries(now).items()}

        async def fetch(_session: object, path: str) -> Any:
            name = names[path]
            self.calls.append(name)
            result = self.responses[name]
            if isinstance(result, BaseException):
                raise result
            return result

        return AsyncMock(side_effect=fetch)


def _ok(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {name: [] for name in treatment_queries(NOW)}
    return {**base, **overrides}


async def _poll(
    coord: NightscoutCoordinator, ns: FakeNightscout, now: datetime = NOW
) -> list[dict[str, Any]]:
    ns.calls.clear()
    coord._async_fetch_json = ns.fetcher(now)  # type: ignore[method-assign]
    return await coord._async_fetch_treatments(MagicMock(), now)


async def test_results_are_merged(hass: HomeAssistant) -> None:
    site = {"eventType": "Site Change"}
    bolus = {"insulin": 1}
    ns = FakeNightscout(_ok(changes=[site], bolus=[bolus, "junk"]))
    assert await _poll(_coordinator(hass), ns) == [site, bolus]


async def test_slow_queries_follow_the_details_interval(hass: HomeAssistant) -> None:
    coord, ns = _coordinator(hass), FakeNightscout(_ok())
    await _poll(coord, ns)
    assert set(ns.calls) == set(treatment_queries(NOW))  # first poll: everything

    await _poll(coord, ns, NOW + timedelta(minutes=1))
    assert SLOW_TREATMENT_QUERIES.isdisjoint(ns.calls)  # fast queries only
    assert len(ns.calls) == len(treatment_queries(NOW)) - len(SLOW_TREATMENT_QUERIES)

    await _poll(coord, ns, NOW + DETAILS)
    assert SLOW_TREATMENT_QUERIES <= set(ns.calls)  # due again


async def test_failed_slow_query_keeps_last_result_and_retries_next_poll(
    hass: HomeAssistant,
) -> None:
    coord = _coordinator(hass)
    site = {"eventType": "Site Change"}
    await _poll(coord, FakeNightscout(_ok(changes=[site])))

    failing = FakeNightscout(_ok(changes=UpdateFailed("timeout: x")))
    rows = await _poll(coord, failing, NOW + DETAILS)
    assert rows == [site]  # last good result, sensors do not flap

    await _poll(coord, failing, NOW + DETAILS + timedelta(minutes=1))
    assert "changes" in failing.calls  # retried on the next poll, not in 10 min


async def test_failed_fast_query_keeps_last_result(hass: HomeAssistant) -> None:
    coord = _coordinator(hass)
    bolus = {"insulin": 1}
    await _poll(coord, FakeNightscout(_ok(bolus=[bolus])))
    rows = await _poll(
        coord, FakeNightscout(_ok(bolus=UpdateFailed("http_502"))), NOW + timedelta(minutes=1)
    )
    assert rows == [bolus]


async def test_auth_failure_fails_the_update(hass: HomeAssistant) -> None:
    with pytest.raises(UpdateFailed, match="authentication_failed"):
        await _poll(
            _coordinator(hass), FakeNightscout(_ok(bolus=UpdateFailed("authentication_failed")))
        )


async def test_cancellation_is_not_swallowed(hass: HomeAssistant) -> None:
    with pytest.raises(asyncio.CancelledError):
        await _poll(_coordinator(hass), FakeNightscout(_ok(carbs=asyncio.CancelledError())))


async def test_profile_follows_the_details_interval(hass: HomeAssistant) -> None:
    coord = _coordinator(hass)
    calls: list[str] = []

    async def fetch(_session: object, path: str) -> Any:
        calls.append(path)
        if path.startswith("/api/v1/treatments.json"):
            return []
        return {} if "status" in path else []

    coord._async_fetch_json = AsyncMock(side_effect=fetch)  # type: ignore[method-assign]
    clock = MagicMock(return_value=NOW)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("custom_components.nightscout.coordinator.dt_util.utcnow", clock)
        mp.setattr("custom_components.nightscout.coordinator.async_get_clientsession", MagicMock())
        await coord._async_update_data()
        assert calls.count("/api/v1/profile.json") == 1
        clock.return_value = NOW + timedelta(minutes=1)
        await coord._async_update_data()
        assert calls.count("/api/v1/profile.json") == 1  # cached
        clock.return_value = NOW + DETAILS
        await coord._async_update_data()
        assert calls.count("/api/v1/profile.json") == 2
