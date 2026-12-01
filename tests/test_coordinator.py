"""Coordinator: queries, slow schedule, failures, auth, caching, cancellation."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qsl, urlsplit

import pytest

pytest.importorskip("homeassistant")

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.nightscout.coordinator import (
    CHANGE_QUERIES,
    ENTRIES_PATH,
    PROFILE_PATH,
    SLOW_TREATMENT_QUERIES,
    STATUS_PATH,
    NightscoutAuthError,
    NightscoutCoordinator,
    devicestatus_path,
    treatment_queries,
)
from custom_components.nightscout.parsers import CHANGE_EVENT_TYPES
from tests import payloads as p

NOW = p.NOW
DETAILS = timedelta(minutes=10)
FAST = set(treatment_queries(NOW)) - SLOW_TREATMENT_QUERIES


def _coordinator(hass: HomeAssistant) -> NightscoutCoordinator:
    return NightscoutCoordinator(
        hass,
        url="https://ns.example",
        api_secret=None,
        update_interval=timedelta(seconds=60),
        details_interval=DETAILS,
    )


def _params(path: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(path).query)


# --- Query building -----------------------------------------------------------


def test_queries_are_bounded_on_both_sides() -> None:
    queries = treatment_queries(NOW)
    for path in queries.values():
        params = dict(_params(path))
        assert path.startswith("/api/v1/treatments.json?")
        assert "find[created_at][$gte]" in params  # never rely on Nightscout's default window
        # Future-dated treatments (eCarbs, scheduled targets) are not fetched as "last".
        assert params["find[created_at][$lte]"] == "2026-01-10T12:05:00Z"  # = parser ceiling
        assert int(params["count"]) <= 10


def test_one_query_per_change_type() -> None:
    queries = treatment_queries(NOW)
    assert tuple(CHANGE_QUERIES.values()) == CHANGE_EVENT_TYPES
    for name, event_type in CHANGE_QUERIES.items():
        params = dict(_params(queries[name]))
        assert (params["find[eventType]"], params["count"]) == (event_type, "1")


def _event_types(path: str) -> list[str]:
    return [v for k, v in _params(path) if k == "find[eventType][$in][]"]


def test_overrides_have_their_own_query() -> None:
    """A newer temporary target must not push a running override out of a count=1 query."""
    queries = treatment_queries(NOW)
    assert _event_types(queries["temp_target"]) == ["Temporary Target"]
    assert _event_types(queries["override"]) == ["Temporary Override", "Exercise"]
    # Long lookback: indefinite overrides can be weeks old.
    assert dict(_params(queries["override"]))["find[created_at][$gte]"] == "2025-10-12T12:00:00Z"


def test_devicestatus_seed_then_window() -> None:
    assert dict(_params(devicestatus_path(NOW, seed=True))) == {"count": "12"}
    window = dict(_params(devicestatus_path(NOW, seed=False)))
    assert window == {"find[created_at][$gte]": "2026-01-10T09:00:00Z", "count": "12"}


# --- Treatment fetching -------------------------------------------------------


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
    ns = FakeNightscout(_ok(change_site_change=[site], bolus=[bolus, "junk"]))
    assert await _poll(_coordinator(hass), ns) == [site, bolus]


async def test_slow_queries_follow_the_details_interval(hass: HomeAssistant) -> None:
    coord, ns = _coordinator(hass), FakeNightscout(_ok())
    await _poll(coord, ns)
    assert set(ns.calls) == set(treatment_queries(NOW))  # first poll: everything

    await _poll(coord, ns, NOW + timedelta(minutes=1))
    assert set(ns.calls) == FAST  # fast queries only

    await _poll(coord, ns, NOW + DETAILS)
    assert set(ns.calls) >= SLOW_TREATMENT_QUERIES  # due again


async def test_failed_slow_query_keeps_last_result_and_retries_next_poll(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    coord = _coordinator(hass)
    site = {"eventType": "Site Change"}
    await _poll(coord, FakeNightscout(_ok(change_site_change=[site])))

    failing = FakeNightscout(_ok(change_site_change=UpdateFailed("timeout")))
    with caplog.at_level(logging.DEBUG):
        rows = await _poll(coord, failing, NOW + DETAILS)
        assert rows == [site]  # last good result, sensors do not flap
        await _poll(coord, failing, NOW + DETAILS + timedelta(minutes=1))
    assert "change_site_change" in failing.calls  # retried on the next poll, not in 10 min
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1  # first failure warns, repeats are debug


async def test_failing_slow_query_backs_off(hass: HomeAssistant) -> None:
    coord = _coordinator(hass)
    await _poll(coord, FakeNightscout(_ok()))
    failing = FakeNightscout(_ok(announcement=UpdateFailed("http_502")))
    asked = []
    for minute in range(10, 20):  # due at 10, then fails every time it is asked
        await _poll(coord, failing, NOW + timedelta(minutes=minute))
        if "announcement" in failing.calls:
            asked.append(minute)
    assert asked == [10, 11, 13, 17]  # retried after 1, 2, 4 minutes...
    await _poll(coord, FakeNightscout(_ok()), NOW + timedelta(minutes=25))
    assert coord._due("announcement", NOW + timedelta(minutes=26)) is False  # back to normal


async def test_failed_fast_query_keeps_last_result(hass: HomeAssistant) -> None:
    coord = _coordinator(hass)
    bolus = {"insulin": 1}
    await _poll(coord, FakeNightscout(_ok(bolus=[bolus])))
    later = NOW + timedelta(minutes=1)
    rows = await _poll(coord, FakeNightscout(_ok(bolus=UpdateFailed("http_502"))), later)
    assert rows == [bolus]


async def test_auth_failure_fails_the_update(hass: HomeAssistant) -> None:
    with pytest.raises(NightscoutAuthError):
        await _poll(_coordinator(hass), FakeNightscout(_ok(bolus=NightscoutAuthError("x"))))


async def test_non_list_answer_is_a_failure(hass: HomeAssistant) -> None:
    coord = _coordinator(hass)
    site = {"eventType": "Site Change"}
    await _poll(coord, FakeNightscout(_ok(change_site_change=[site])))
    error_object = FakeNightscout(_ok(change_site_change={"status": 500}))
    assert await _poll(coord, error_object, NOW + DETAILS) == [site]
    assert "treatments (change_site_change)" in coord.diagnostics()["failing"]
    await _poll(coord, error_object, NOW + DETAILS + timedelta(minutes=1))
    assert "change_site_change" in error_object.calls  # retried, not marked as fetched


async def test_cancellation_is_not_swallowed(hass: HomeAssistant) -> None:
    with pytest.raises(asyncio.CancelledError):
        await _poll(_coordinator(hass), FakeNightscout(_ok(carbs=asyncio.CancelledError())))


# --- Full update ------------------------------------------------------------------


class FakeServer:
    """Answers every endpoint of a full update."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.fail: dict[str, Exception] = {}
        self.status: Any = p.STATUS
        self.devicestatus: Any = p.DEVICESTATUS

    async def fetch(self, _session: object, path: str) -> Any:
        self.calls.append(path)
        for prefix, err in self.fail.items():
            if path.startswith(prefix):
                raise err
        if path == STATUS_PATH:
            return self.status
        if path == ENTRIES_PATH:
            return p.ENTRIES
        if path.startswith("/api/v1/devicestatus.json"):
            return self.devicestatus
        if path == PROFILE_PATH:
            return p.PROFILE
        return []

    def count(self, prefix: str) -> int:
        return sum(1 for c in self.calls if c.startswith(prefix))


@pytest.fixture
def server(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch) -> FakeServer:
    fake = FakeServer()
    monkeypatch.setattr(
        "custom_components.nightscout.coordinator.async_get_clientsession", MagicMock()
    )
    return fake


async def _update(
    coord: NightscoutCoordinator, server: FakeServer, now: datetime, mp: pytest.MonkeyPatch
) -> Any:
    coord._async_fetch_json = AsyncMock(side_effect=server.fetch)  # type: ignore[method-assign]
    mp.setattr("custom_components.nightscout.coordinator.dt_util.utcnow", lambda: now)
    return await coord._async_update_data()


async def test_profile_and_status_follow_the_details_interval(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord = _coordinator(hass)
    await _update(coord, server, NOW, monkeypatch)
    await _update(coord, server, NOW + timedelta(minutes=1), monkeypatch)
    assert (server.count(PROFILE_PATH), server.count(STATUS_PATH)) == (1, 1)
    await _update(coord, server, NOW + DETAILS, monkeypatch)
    assert (server.count(PROFILE_PATH), server.count(STATUS_PATH)) == (2, 2)


async def test_failed_profile_keeps_the_cached_one(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord = _coordinator(hass)
    await _update(coord, server, NOW, monkeypatch)
    server.fail[PROFILE_PATH] = UpdateFailed("http_502")
    data = await _update(coord, server, NOW + DETAILS, monkeypatch)
    assert data.profile.name == "Main"


async def test_first_profile_failure_fails_the_update(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.fail[PROFILE_PATH] = UpdateFailed("http_502")
    with pytest.raises(UpdateFailed):
        await _update(_coordinator(hass), server, NOW, monkeypatch)


MMOL_STATUS = {**p.STATUS, "settings": {**p.STATUS["settings"], "units": "mmol"}}


async def test_failed_status_keeps_the_cached_one(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord = _coordinator(hass)
    server.status = MMOL_STATUS
    await _update(coord, server, NOW, monkeypatch)
    server.fail[STATUS_PATH] = UpdateFailed("http_502")
    data = await _update(coord, server, NOW + DETAILS, monkeypatch)
    assert data.glucose_unit == "mmol/L"


@pytest.mark.parametrize("body", [[], None, "maintenance"])
async def test_unexpected_status_body_does_not_flip_units(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch, body: Any
) -> None:
    coord = _coordinator(hass)
    server.status = MMOL_STATUS
    await _update(coord, server, NOW, monkeypatch)
    server.status = body
    data = await _update(coord, server, NOW + DETAILS, monkeypatch)
    assert data.glucose_unit == "mmol/L"
    assert data.thresholds.low is not None


async def test_first_status_failure_fails_the_update(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.status = []
    with pytest.raises(UpdateFailed):
        await _update(_coordinator(hass), server, NOW, monkeypatch)


async def test_seed_runs_once_on_a_cgm_only_site(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord = _coordinator(hass)
    server.devicestatus = []
    await _update(coord, server, NOW, monkeypatch)
    later = NOW + timedelta(minutes=1)
    await _update(coord, server, later, monkeypatch)
    assert server.calls.count(devicestatus_path(NOW, seed=True)) == 1
    assert devicestatus_path(later, seed=False) in server.calls


async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.fail[ENTRIES_PATH] = NightscoutAuthError("authentication_failed")
    with pytest.raises(ConfigEntryAuthFailed):
        await _update(_coordinator(hass), server, NOW, monkeypatch)


async def test_devicestatus_window_after_seed_and_rows_remembered(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord = _coordinator(hass)
    await _update(coord, server, NOW, monkeypatch)
    assert any(c == devicestatus_path(NOW, seed=True) for c in server.calls)

    # Phone goes quiet: the window returns nothing; the remembered rows keep
    # "loop last ran" known, and the values are stale.
    server.calls.clear()
    original = server.fetch

    async def quiet(_session: object, path: str) -> Any:
        if path.startswith("/api/v1/devicestatus.json"):
            server.calls.append(path)
            return []
        return await original(_session, path)

    server.fetch = quiet  # type: ignore[method-assign]
    later = NOW + timedelta(hours=1)
    data = await _update(coord, server, later, monkeypatch)
    assert devicestatus_path(later, seed=False) in server.calls
    assert data.loop.last_run == p.ago(minutes=2)
    assert data.loop.stale is True
    assert data.iob.total is None


async def test_loop_row_pushed_out_by_a_busy_uploader_is_remembered(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """devicestatus count is small: a frequent second uploader can fill a page."""
    coord = _coordinator(hass)
    await _update(coord, server, NOW, monkeypatch)
    later = NOW + timedelta(minutes=1)
    server.devicestatus = [
        {"created_at": p.iso(later - timedelta(seconds=5 * i)), "device": "busy", "uploaderBattery": 50}
        for i in range(12)
    ]
    data = await _update(coord, server, later, monkeypatch)
    assert data.iob.total == 2.31  # newest loop row from the previous poll
    assert data.loop.stale is False


async def test_diagnostics_has_state_but_no_url(
    hass: HomeAssistant, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    coord = _coordinator(hass)
    await _update(coord, server, NOW, monkeypatch)
    diag = coord.diagnostics()
    assert diag["details_interval_minutes"] == 10
    assert diag["fetched_at"]["profile"] == NOW.isoformat()
    assert diag["remembered_status_rows"] >= 1
    assert "ns.example" not in repr(diag)
