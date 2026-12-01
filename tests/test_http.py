"""HTTP answers mapped to update errors (auth -> reauth, others -> unavailable)."""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.nightscout.auth import auth_headers
from custom_components.nightscout.coordinator import (
    STATUS_PATH,
    NightscoutAuthError,
    NightscoutCoordinator,
)

BASE = "https://ns.example"
URL = f"{BASE}{STATUS_PATH}"


def _coordinator(hass: HomeAssistant, secret: str | None = None) -> NightscoutCoordinator:
    return NightscoutCoordinator(
        hass, url=BASE, api_secret=secret, update_interval=timedelta(seconds=60)
    )


async def _fetch(hass: HomeAssistant, secret: str | None = None) -> object:
    coord = _coordinator(hass, secret)
    return await coord._async_fetch_required(async_get_clientsession(hass), STATUS_PATH)


@pytest.mark.parametrize("status", [401, 403])
async def test_rejected_credentials_are_auth_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, status: int
) -> None:
    aioclient_mock.get(URL, status=status)
    with pytest.raises(NightscoutAuthError):
        await _fetch(hass)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"status": 404}, "http_404"),
        ({"status": 502}, "http_502"),
        ({"exc": TimeoutError()}, "timeout"),
        ({"exc": aiohttp.ClientConnectionError()}, "cannot_connect"),
        ({"text": "{not json"}, "unexpected"),  # proxy page / truncated body
    ],
)
async def test_other_failures_are_plain_update_errors(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, kwargs: dict, message: str
) -> None:
    aioclient_mock.get(URL, **kwargs)
    with pytest.raises(UpdateFailed) as err:
        await _fetch(hass)
    assert not isinstance(err.value, NightscoutAuthError)
    assert str(err.value).startswith(message)


async def test_hex_secret_falls_back_to_hashed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A 40-hex API secret is sent as is first; when refused, hashed, and that sticks."""
    secret = "0123456789abcdef0123456789abcdef01234567"
    hashed = hashlib.sha1(secret.encode()).hexdigest()
    aioclient_mock.get(URL, status=401)
    coord = _coordinator(hass, secret)
    with pytest.raises(NightscoutAuthError):
        await coord._async_fetch_required(async_get_clientsession(hass), STATUS_PATH)
    sent = [headers["api-secret"] for *_, headers in aioclient_mock.mock_calls]
    assert sent == [secret, hashed]
    assert coord._headers() == {"api-secret": hashed}


async def test_hashed_secret_header_is_sent(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    aioclient_mock.get(URL, json={"status": "ok"})
    assert await _fetch(hass, "my-long-api-secret") == {"status": "ok"}
    _, _, _, headers = aioclient_mock.mock_calls[0]
    assert headers == auth_headers("my-long-api-secret")
