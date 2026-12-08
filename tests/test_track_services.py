"""Tests for the track_clients and untrack_clients services."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
import probatio as vol
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omada_open_api import async_setup
from custom_components.omada_open_api.const import CONF_SELECTED_CLIENTS, DOMAIN
from custom_components.omada_open_api.types import OmadaRuntimeData

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


def _entry(
    hass: HomeAssistant,
    selected: list[str],
    live: list[str],
    state: ConfigEntryState = ConfigEntryState.LOADED,
) -> MockConfigEntry:
    """Add a loaded Omada entry with the given selection and live clients."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={},
        options={"other": 1, CONF_SELECTED_CLIENTS: selected},
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, state)
    coordinator = MagicMock()
    coordinator.data = {"all_clients": [{"mac": mac} for mac in live]}
    entry.runtime_data = MagicMock(
        spec=OmadaRuntimeData, coordinators={"site": coordinator}
    )
    return entry


async def _call(hass: HomeAssistant, service: str, data: dict[str, object]) -> None:
    await async_setup(hass, {})
    await hass.services.async_call(DOMAIN, service, data, blocking=True)


async def test_track_macs_uses_controller_spelling_and_omada_format(
    hass: HomeAssistant,
) -> None:
    """A live client keeps the controller's spelling, others get the Omada format."""
    entry = _entry(hass, ["11-22-33-44-55-66"], live=["AA:BB:CC:DD:EE:01"])

    await _call(
        hass,
        "track_clients",
        {"macs": ["aa-bb-cc-dd-ee-01", "ab:cd:ef:01:02:03", "11:22:33:44:55:66"]},
    )

    assert entry.options[CONF_SELECTED_CLIENTS] == [
        "11-22-33-44-55-66",
        "AA:BB:CC:DD:EE:01",
        "AB-CD-EF-01-02-03",
    ]
    assert entry.options["other"] == 1


async def test_track_all_connected_adds_every_live_client_once(
    hass: HomeAssistant,
) -> None:
    """all_connected tracks each connected client; tracked ones are not repeated."""
    entry = _entry(
        hass,
        ["AA-BB-CC-DD-EE-01"],
        live=["AA-BB-CC-DD-EE-01", "AA-BB-CC-DD-EE-02"],
    )

    await _call(hass, "track_clients", {"all_connected": True})

    assert entry.options[CONF_SELECTED_CLIENTS] == [
        "AA-BB-CC-DD-EE-01",
        "AA-BB-CC-DD-EE-02",
    ]


async def test_track_without_macs_or_all_connected_is_rejected(
    hass: HomeAssistant,
) -> None:
    """One of macs or all_connected is required."""
    _entry(hass, [], live=[])
    with pytest.raises(vol.Invalid):
        await _call(hass, "track_clients", {})


async def test_track_invalid_mac_is_rejected(hass: HomeAssistant) -> None:
    """A malformed MAC does not reach the options."""
    entry = _entry(hass, [], live=[])
    with pytest.raises(vol.Invalid):
        await _call(hass, "track_clients", {"macs": ["not-a-mac"]})
    assert entry.options[CONF_SELECTED_CLIENTS] == []


async def test_untrack_removes_any_mac_spelling(hass: HomeAssistant) -> None:
    """untrack_clients matches regardless of separator and case."""
    entry = _entry(
        hass,
        ["AA-BB-CC-DD-EE-01", "AA:BB:CC:DD:EE:02", "AA-BB-CC-DD-EE-03"],
        live=[],
    )

    await _call(
        hass,
        "untrack_clients",
        {"macs": ["aa:bb:cc:dd:ee:01", "AA-BB-CC-DD-EE-02", "00-00-00-00-00-09"]},
    )

    assert entry.options[CONF_SELECTED_CLIENTS] == ["AA-BB-CC-DD-EE-03"]


async def test_no_change_does_not_update_entry(hass: HomeAssistant) -> None:
    """An unchanged selection leaves the entry (and so its reload) alone."""
    entry = _entry(hass, ["AA-BB-CC-DD-EE-01"], live=[])
    version = entry.modified_at

    await _call(hass, "untrack_clients", {"macs": ["00-00-00-00-00-09"]})
    await hass.services.async_call(
        DOMAIN, "track_clients", {"macs": ["aa:bb:cc:dd:ee:01"]}, blocking=True
    )

    assert entry.modified_at == version


async def test_unloaded_entry_is_rejected(hass: HomeAssistant) -> None:
    """A target entry that is not loaded raises a validation error."""
    entry = _entry(hass, [], live=[], state=ConfigEntryState.NOT_LOADED)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "track_clients",
            {"config_entry_id": entry.entry_id, "macs": ["AA-BB-CC-DD-EE-01"]},
        )
