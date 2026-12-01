"""Config flow for Nightscout."""

# Schemas use voluptuous, which every supported Home Assistant (2024.12+)
# accepts; newer cores type data_schema as probatio, hence the mypy override
# for this module (see mypy.ini).

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

import aiohttp
import voluptuous as vol
from aiohttp import ClientTimeout
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .auth import auth_header_candidates
from .const import (
    CONF_ALLOW_HTTP,
    CONF_API_SECRET,
    CONF_DETAILS_INTERVAL,
    CONF_SCAN_INTERVAL,
    CONF_URL,
    DEFAULT_DETAILS_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_DETAILS_INTERVAL,
    MAX_SCAN_INTERVAL,
    MIN_DETAILS_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .url import normalize_nightscout_url

STEP_USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): str,
        vol.Optional(CONF_ALLOW_HTTP, default=False): bool,
    }
)

STEP_SECRET_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_API_SECRET, default=""): str,
    }
)


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, str]:
    """Validate user input and return title for the entry."""
    url = normalize_nightscout_url(data[CONF_URL], allow_http=data.get(CONF_ALLOW_HTTP, False))
    session = async_get_clientsession(hass)
    timeout = ClientTimeout(total=30)

    async def check(headers: dict[str, str]) -> None:
        # status.json can be readable while the data is not, so check entries too.
        for path in ("/api/v1/status.json", "/api/v1/entries.json?count=1"):
            try:
                async with session.get(f"{url}{path}", headers=headers, timeout=timeout) as resp:
                    if resp.status in (401, 403):
                        raise InvalidAuth
                    if resp.status >= 400:
                        raise CannotConnect
                    await resp.json()
            except InvalidAuth:
                raise
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise CannotConnect from err

    candidates = auth_header_candidates(data.get(CONF_API_SECRET))
    for index, headers in enumerate(candidates):
        try:
            await check(headers)
            break
        except InvalidAuth:
            if index == len(candidates) - 1:
                raise

    parsed = urlparse(url)
    title = parsed.netloc or url
    return {"title": title, "url": url}


class CannotConnect(Exception):
    """Unable to connect to Nightscout."""


class InvalidAuth(Exception):
    """Invalid API secret."""


class NightscoutConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Nightscout config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize flow."""
        self._user_input: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for Nightscout URL."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                normalize_nightscout_url(
                    user_input[CONF_URL], allow_http=user_input.get(CONF_ALLOW_HTTP, False)
                )
            except ValueError:
                errors["base"] = "http_not_allowed"
            else:
                self._user_input = user_input
                return await self.async_step_api_secret()

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_SCHEMA,
            errors=errors,
        )

    async def async_step_api_secret(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Optional API secret."""
        errors: dict[str, str] = {}

        if user_input is not None:
            merged = {**self._user_input, **user_input}
            try:
                info = await validate_input(self.hass, merged)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except ValueError:
                errors["base"] = "http_not_allowed"
            else:
                parsed = urlparse(info["url"])
                unique_base = (parsed.netloc + parsed.path.rstrip("/")).lower()
                if not unique_base:
                    unique_base = info["url"].lower()
                await self.async_set_unique_id(unique_base)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=info["title"],
                    data={
                        CONF_URL: info["url"],
                        CONF_API_SECRET: (user_input.get(CONF_API_SECRET) or "").strip(),
                        CONF_ALLOW_HTTP: self._user_input.get(CONF_ALLOW_HTTP, False),
                    },
                    options={CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL},
                )

        return self.async_show_form(
            step_id="api_secret",
            data_schema=STEP_SECRET_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Nightscout rejected the stored API secret."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API secret and check it before saving."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, CONF_API_SECRET: (user_input.get(CONF_API_SECRET) or "").strip()}
            try:
                await validate_input(self.hass, data)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            else:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_SECRET_SCHEMA,
            errors=errors,
            description_placeholders={"site": entry.title},
        )

    @staticmethod
    @config_entries.callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> NightscoutOptionsFlow:
        """Options flow."""
        return NightscoutOptionsFlow()


class NightscoutOptionsFlow(config_entries.OptionsFlow):
    """Nightscout options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage options."""
        if user_input is not None:
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        current = options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        details = options.get(CONF_DETAILS_INTERVAL, DEFAULT_DETAILS_INTERVAL)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=current,
                    ): vol.All(vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL)),
                    vol.Required(
                        CONF_DETAILS_INTERVAL,
                        default=details,
                    ): vol.All(
                        vol.Coerce(int),
                        vol.Range(min=MIN_DETAILS_INTERVAL, max=MAX_DETAILS_INTERVAL),
                    ),
                }
            ),
        )
