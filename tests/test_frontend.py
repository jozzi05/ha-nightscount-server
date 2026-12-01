"""Card registration: optional, so it must never break the integration."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

pytest.importorskip("homeassistant")

import custom_components.nightscout as integration
from custom_components.nightscout import CARD_URL, _async_register_frontend


class StorageResources:
    """Storage-mode Lovelace resources (editable)."""

    loaded = True

    def __init__(self, items: list[dict[str, Any]] | None = None) -> None:
        self.items = items or []
        self.async_create_item = AsyncMock()
        self.async_update_item = AsyncMock()

    def async_items(self) -> list[dict[str, Any]]:
        return self.items


class YamlResources:
    """YAML-mode resources: read only, no create / update."""

    loaded = True

    def async_items(self) -> list[dict[str, Any]]:
        return []


@pytest.fixture
def hass(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(integration, "_FRONTEND_REGISTERED", False)
    return SimpleNamespace(
        data={}, http=SimpleNamespace(async_register_static_paths=AsyncMock())
    )


async def test_creates_the_resource(hass: Any) -> None:
    resources = StorageResources()
    hass.data["lovelace"] = SimpleNamespace(resources=resources)
    await _async_register_frontend(hass)
    resources.async_create_item.assert_awaited_once()
    assert resources.async_create_item.await_args.args[0]["url"].startswith(CARD_URL)


async def test_older_cores_keep_resources_in_a_dict(hass: Any) -> None:
    resources = StorageResources()
    hass.data["lovelace"] = {"resources": resources}
    await _async_register_frontend(hass)
    resources.async_create_item.assert_awaited_once()


async def test_updates_an_old_version(hass: Any) -> None:
    resources = StorageResources([{"id": "1", "url": f"{CARD_URL}?v=0.0.1"}])
    hass.data["lovelace"] = SimpleNamespace(resources=resources)
    await _async_register_frontend(hass)
    resources.async_update_item.assert_awaited_once()
    resources.async_create_item.assert_not_awaited()


@pytest.mark.parametrize("lovelace", [SimpleNamespace(resources=YamlResources()), None])
async def test_yaml_mode_or_no_lovelace_is_skipped(hass: Any, lovelace: Any) -> None:
    if lovelace is not None:
        hass.data["lovelace"] = lovelace
    await _async_register_frontend(hass)
    assert integration._FRONTEND_REGISTERED  # static path registered once


async def test_static_path_is_registered_once_even_after_an_error(hass: Any) -> None:
    broken = StorageResources()
    broken.async_create_item = AsyncMock(side_effect=RuntimeError)
    hass.data["lovelace"] = SimpleNamespace(resources=broken)
    with pytest.raises(RuntimeError):
        await _async_register_frontend(hass)  # fails after the route was added
    await _async_register_frontend(hass)  # next entry / reload
    hass.http.async_register_static_paths.assert_awaited_once()


async def test_setup_survives_a_failing_card() -> None:
    entry = MagicMock()
    hass = MagicMock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()
    coordinator = MagicMock(async_config_entry_first_refresh=AsyncMock())
    with (
        patch.object(integration, "_async_register_frontend", AsyncMock(side_effect=KeyError)),
        patch(
            "custom_components.nightscout.coordinator.NightscoutCoordinator",
            return_value=coordinator,
        ),
    ):
        entry.options = {}
        entry.data = {"url": "https://ns.example"}
        assert await integration.async_setup_entry(hass, entry)
    hass.config_entries.async_forward_entry_setups.assert_awaited_once()
