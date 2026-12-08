"""Tests for the rename_client service."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import probatio as vol
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omada_open_api import async_setup
from custom_components.omada_open_api.api import OmadaApiError
from custom_components.omada_open_api.const import DOMAIN
from custom_components.omada_open_api.types import OmadaRuntimeData

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


def _entry(
    hass: HomeAssistant, sites: dict[str, list[str]]
) -> tuple[MockConfigEntry, AsyncMock]:
    """Add a loaded entry whose sites list the given connected client MACs."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    coordinators = {}
    for site_id, macs in sites.items():
        coordinator = MagicMock()
        coordinator.data = {"all_clients": [{"mac": mac} for mac in macs]}
        coordinators[site_id] = coordinator
    api = MagicMock()
    api.rename_client = AsyncMock()
    entry.runtime_data = MagicMock(
        spec=OmadaRuntimeData, coordinators=coordinators, api_client=api
    )
    return entry, api.rename_client


async def _call(hass: HomeAssistant, data: dict[str, object]) -> None:
    await async_setup(hass, {})
    await hass.services.async_call(DOMAIN, "rename_client", data, blocking=True)


async def test_renames_in_the_clients_site_with_controller_spelling(
    hass: HomeAssistant,
) -> None:
    """The client's site and MAC spelling come from the connected clients."""
    _, rename = _entry(
        hass, {"site_a": ["AA-BB-CC-DD-EE-01"], "site_b": ["AA:BB:CC:DD:EE:02"]}
    )

    await _call(hass, {"mac": "aa-bb-cc-dd-ee-02", "name": "Living room TV"})

    rename.assert_awaited_once_with("site_b", "AA:BB:CC:DD:EE:02", "Living room TV")


async def test_offline_client_on_single_site_uses_omada_format(
    hass: HomeAssistant,
) -> None:
    """With one site, an unlisted client is renamed there, MAC in Omada format."""
    _, rename = _entry(hass, {"site_a": []})

    await _call(hass, {"mac": "aa:bb:cc:dd:ee:09", "name": "Printer"})

    rename.assert_awaited_once_with("site_a", "AA-BB-CC-DD-EE-09", "Printer")


async def test_offline_client_on_several_sites_is_rejected(
    hass: HomeAssistant,
) -> None:
    """Without a known site the service fails instead of guessing."""
    _, rename = _entry(hass, {"site_a": [], "site_b": []})

    with pytest.raises(ServiceValidationError):
        await _call(hass, {"mac": "aa:bb:cc:dd:ee:09", "name": "Printer"})

    rename.assert_not_awaited()


@pytest.mark.parametrize(
    "data",
    [
        {"mac": "not-a-mac", "name": "x"},
        {"mac": "AA-BB-CC-DD-EE-01", "name": ""},
        {"mac": "AA-BB-CC-DD-EE-01"},
    ],
)
async def test_invalid_input_is_rejected(
    hass: HomeAssistant, data: dict[str, object]
) -> None:
    """Malformed MAC, empty name or missing name never reach the controller."""
    _, rename = _entry(hass, {"site_a": ["AA-BB-CC-DD-EE-01"]})

    with pytest.raises(vol.Invalid):
        await _call(hass, data)

    rename.assert_not_awaited()


async def test_controller_error_becomes_home_assistant_error(
    hass: HomeAssistant,
) -> None:
    """A failing controller call surfaces as a translated error carrying the MAC."""
    _, rename = _entry(hass, {"site_a": ["AA-BB-CC-DD-EE-01"]})
    rename.side_effect = OmadaApiError("boom")

    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, {"mac": "AA-BB-CC-DD-EE-01", "name": "x"})

    assert err.value.translation_key == "client_rename_failed"
    assert err.value.translation_placeholders == {"mac": "AA-BB-CC-DD-EE-01"}
