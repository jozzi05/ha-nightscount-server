"""Config flow user path: URL -> credentials -> entry (real validate_input)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    mock_integration,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.nightscout.auth import auth_headers
from custom_components.nightscout.const import (
    CONF_ALLOW_HTTP,
    CONF_API_SECRET,
    CONF_URL,
    DOMAIN,
)

BASE = "https://ns.example.com"
STATUS = f"{BASE}/api/v1/status.json"
ENTRIES = f"{BASE}/api/v1/entries.json?count=1"


@pytest.fixture(autouse=True)
def _custom_integrations(hass: HomeAssistant, enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/nightscout (card dependencies mocked)."""
    for dependency in ("http", "frontend", "lovelace"):
        mock_integration(hass, MockModule(dependency))


@pytest.fixture(autouse=True)
def _no_setup() -> Any:
    with patch("custom_components.nightscout.async_setup_entry", AsyncMock(return_value=True)):
        yield


async def _to_secret_step(hass: HomeAssistant, url: str = " ns.example.com/ ") -> dict[str, Any]:
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert (flow["type"], flow["step_id"]) == ("form", "user")
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_URL: url})
    assert (result["type"], result["step_id"]) == ("form", "api_secret")
    return result


async def test_creates_entry(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    aioclient_mock.get(STATUS, json={"status": "ok"})
    aioclient_mock.get(ENTRIES, json=[])
    step = await _to_secret_step(hass)
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], {CONF_API_SECRET: " my-long-api-secret "}
    )
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert result["title"] == "ns.example.com"
    assert result["data"] == {
        CONF_URL: BASE,
        CONF_API_SECRET: "my-long-api-secret",
        CONF_ALLOW_HTTP: False,
    }
    assert result["result"].unique_id == "ns.example.com"
    # Both checks sent the hashed secret.
    assert [c[3] for c in aioclient_mock.mock_calls] == [auth_headers("my-long-api-secret")] * 2


async def test_rejects_plain_http(hass: HomeAssistant) -> None:
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_URL: "http://ns.example.com"}
    )
    assert (result["type"], result["errors"]) == ("form", {"base": "http_not_allowed"})


@pytest.mark.parametrize(
    ("status_kwargs", "entries_kwargs", "error"),
    [
        ({"status": 401}, {"json": []}, "invalid_auth"),
        # status.json is public, the data is not: still a credentials problem.
        ({"json": {"status": "ok"}}, {"status": 401}, "invalid_auth"),
        ({"status": 500}, {"json": []}, "cannot_connect"),
        ({"exc": TimeoutError()}, {"json": []}, "cannot_connect"),
    ],
)
async def test_errors_are_shown_on_the_form(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    status_kwargs: dict[str, Any],
    entries_kwargs: dict[str, Any],
    error: str,
) -> None:
    aioclient_mock.get(STATUS, **status_kwargs)
    aioclient_mock.get(ENTRIES, **entries_kwargs)
    step = await _to_secret_step(hass)
    result = await hass.config_entries.flow.async_configure(
        step["flow_id"], {CONF_API_SECRET: "x"}
    )
    assert (result["type"], result["errors"]) == ("form", {"base": error})


async def test_same_site_twice_is_aborted(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    MockConfigEntry(domain=DOMAIN, unique_id="ns.example.com", data={CONF_URL: BASE}).add_to_hass(
        hass
    )
    aioclient_mock.get(STATUS, json={"status": "ok"})
    aioclient_mock.get(ENTRIES, json=[])
    step = await _to_secret_step(hass, "https://NS.example.com")
    result = await hass.config_entries.flow.async_configure(step["flow_id"], {})
    assert (result["type"], result["reason"]) == ("abort", "already_configured")
