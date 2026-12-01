"""Coordinator: treatment queries, partial failures, auth and cancellation."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip("homeassistant")

from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.nightscout.coordinator import (
    NightscoutCoordinator,
    treatment_queries,
)
from custom_components.nightscout.parsers import CHANGE_EVENT_TYPES
from tests.payloads import NOW


def _coordinator() -> NightscoutCoordinator:
    coord = NightscoutCoordinator.__new__(NightscoutCoordinator)
    coord._url = "https://ns.example"
    coord._api_secret = None
    coord._treatment_cache = {}
    return coord


def _params(path: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(path).query)


def test_queries_are_bounded_and_cover_every_change_type() -> None:
    queries = treatment_queries(NOW)
    assert set(queries) == {"changes", "temp_target", "temp_basal", "announcement", "bolus", "carbs"}
    for path in queries.values():
        params = dict(_params(path))
        assert path.startswith("/api/v1/treatments.json?")
        assert "find[created_at][$gte]" in params  # never rely on Nightscout's default window
        assert int(params["count"]) <= 100
    in_types = [v for k, v in _params(queries["changes"]) if k == "find[eventType][$in][]"]
    assert tuple(in_types) == CHANGE_EVENT_TYPES


def _fetcher(responses: dict[str, Any]) -> AsyncMock:
    """Fake ``_async_fetch_json``: look up the response by query name."""
    by_path = {path: responses[name] for name, path in treatment_queries(NOW).items()}

    async def fetch(_session: object, path: str) -> Any:
        result = by_path[path]
        if isinstance(result, BaseException):
            raise result
        return result

    return AsyncMock(side_effect=fetch)


async def _fetch(coord: NightscoutCoordinator, responses: dict[str, Any]) -> list[dict[str, Any]]:
    coord._async_fetch_json = _fetcher(responses)  # type: ignore[method-assign]
    return await coord._async_fetch_treatments(MagicMock(), NOW)


def _ok(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {name: [] for name in treatment_queries(NOW)}
    return {**base, **overrides}


async def test_results_are_merged() -> None:
    site = {"eventType": "Site Change"}
    bolus = {"insulin": 1}
    assert await _fetch(_coordinator(), _ok(changes=[site], bolus=[bolus, "junk"])) == [site, bolus]


async def test_failed_query_keeps_last_good_result() -> None:
    coord = _coordinator()
    site = {"eventType": "Site Change"}
    await _fetch(coord, _ok(changes=[site]))
    rows = await _fetch(coord, _ok(changes=UpdateFailed("timeout: x")))
    assert rows == [site]


async def test_auth_failure_fails_the_update() -> None:
    with pytest.raises(UpdateFailed, match="authentication_failed"):
        await _fetch(_coordinator(), _ok(bolus=UpdateFailed("authentication_failed")))


async def test_cancellation_is_not_swallowed() -> None:
    with pytest.raises(asyncio.CancelledError):
        await _fetch(_coordinator(), _ok(carbs=asyncio.CancelledError()))
