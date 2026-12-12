"""Tests for Omada switch entities (PoE and client block)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError

from custom_components.omada_open_api.api import OmadaApiError
from custom_components.omada_open_api.clients import process_client
from custom_components.omada_open_api.const import DOMAIN
from custom_components.omada_open_api.coordinator import (
    OmadaClientCoordinator,
    OmadaSiteCoordinator,
)
from custom_components.omada_open_api.switch import (
    OmadaApLedSwitch,
    OmadaApSsidSwitch,
    OmadaClientBlockSwitch,
    OmadaLedSwitch,
    OmadaPoeSwitch,
    OmadaSsidSwitch,
    async_setup_entry,
)

from .conftest import SAMPLE_CLIENT_WIRELESS, TEST_SITE_ID, TEST_SITE_NAME

# ---------------------------------------------------------------------------
# Sample data
# ---------------------------------------------------------------------------

SAMPLE_PORT_ENABLED = {
    "switch_mac": "AA-BB-CC-DD-EE-02",
    "switch_name": "Core Switch",
    "port": 1,
    "port_name": "Port 1",
    "poe_enabled": True,
    "power": 12.5,
    "voltage": 53.2,
    "current": 235.0,
    "poe_status": 1.0,
    "pd_class": "Class 4",
    "poe_display_type": 4,
    "connected_status": 0,
}

SAMPLE_PORT_DISABLED = {
    "switch_mac": "AA-BB-CC-DD-EE-02",
    "switch_name": "Core Switch",
    "port": 2,
    "port_name": "Port 2",
    "poe_enabled": False,
    "power": 0.0,
    "voltage": 0.0,
    "current": 0.0,
    "poe_status": 0.0,
    "pd_class": "",
    "poe_display_type": 4,
    "connected_status": 1,
}


def _build_coordinator_data(
    poe_ports: dict | None = None,
) -> dict:
    """Build coordinator data dict with PoE ports."""
    return {
        "devices": {},
        "poe_ports": poe_ports or {},
        "poe_budget": {},
        "site_id": TEST_SITE_ID,
        "site_name": TEST_SITE_NAME,
    }


def _create_switch(
    hass: HomeAssistant,
    port_key: str,
    poe_ports: dict,
) -> OmadaPoeSwitch:
    """Create an OmadaPoeSwitch with a mock coordinator."""
    api_client = MagicMock()
    api_client.set_port_profile_override = AsyncMock()
    api_client.set_port_poe_mode = AsyncMock()
    api_client.set_port_poe_via_port_patch = AsyncMock()

    coordinator = OmadaSiteCoordinator(
        hass=hass,
        api_client=api_client,
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
    )
    coordinator.data = _build_coordinator_data(poe_ports)

    return OmadaPoeSwitch(coordinator=coordinator, port_key=port_key)


# ---------------------------------------------------------------------------
# Initialization & identity
# ---------------------------------------------------------------------------


def test_unique_id(hass: HomeAssistant) -> None:
    """Test unique ID format."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    assert switch.unique_id == "AA-BB-CC-DD-EE-02_port1_poe"


def test_name(hass: HomeAssistant) -> None:
    """Test entity name."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    assert switch.translation_key == "poe"
    assert switch.translation_placeholders == {"port_name": "Port 1"}


def test_device_info(hass: HomeAssistant) -> None:
    """Test device info links to parent switch."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    assert switch.device_info == {"identifiers": {(DOMAIN, "AA-BB-CC-DD-EE-02")}}


# ---------------------------------------------------------------------------
# State: is_on
# ---------------------------------------------------------------------------


def test_is_on_enabled(hass: HomeAssistant) -> None:
    """Test is_on when PoE is enabled."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    assert switch.is_on is True


def test_is_on_disabled(hass: HomeAssistant) -> None:
    """Test is_on when PoE is disabled."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_2", {"AA-BB-CC-DD-EE-02_2": SAMPLE_PORT_DISABLED}
    )
    assert switch.is_on is False


def test_is_on_missing_port(hass: HomeAssistant) -> None:
    """Test is_on when port data is missing."""
    switch = _create_switch(hass, "AA-BB-CC-DD-EE-02_1", {})
    assert switch.is_on is None


# ---------------------------------------------------------------------------
# Extra state attributes
# ---------------------------------------------------------------------------


def test_extra_state_attributes(hass: HomeAssistant) -> None:
    """Test extra state attributes with port data."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    attrs = switch.extra_state_attributes
    assert attrs["port"] == 1
    assert attrs["port_name"] == "Port 1"
    assert attrs["power"] == 12.5
    assert attrs["voltage"] == 53.2
    assert attrs["current"] == 235.0


def test_extra_state_attributes_missing_port(hass: HomeAssistant) -> None:
    """Test extra state attributes when port data is missing."""
    switch = _create_switch(hass, "AA-BB-CC-DD-EE-02_1", {})
    assert switch.extra_state_attributes == {}


# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------


def test_available_with_data(hass: HomeAssistant) -> None:
    """Test entity is available when port data exists."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    # Simulate successful update.
    switch.coordinator.last_update_success = True
    assert switch.available is True


def test_unavailable_missing_port(hass: HomeAssistant) -> None:
    """Test entity is unavailable when port data is missing."""
    switch = _create_switch(hass, "AA-BB-CC-DD-EE-02_1", {})
    switch.coordinator.last_update_success = True
    assert switch.available is False


def test_unavailable_coordinator_failure(hass: HomeAssistant) -> None:
    """Test entity is unavailable when coordinator fails."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    switch.coordinator.last_update_success = False
    assert switch.available is False


# ---------------------------------------------------------------------------
# Turn on / turn off
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_on(hass: HomeAssistant) -> None:
    """Test turning PoE on enables profile override and sets PoE mode."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client

    with patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()):
        await switch.async_turn_on()

    api.set_port_profile_override.assert_awaited_once_with(
        TEST_SITE_ID, "AA-BB-CC-DD-EE-02", 1, enable=True
    )
    api.set_port_poe_mode.assert_awaited_once_with(
        TEST_SITE_ID, "AA-BB-CC-DD-EE-02", 1, poe_enabled=True
    )


@pytest.mark.asyncio
async def test_turn_off(hass: HomeAssistant) -> None:
    """Test turning PoE off enables profile override and disables PoE mode."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client

    with patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()):
        await switch.async_turn_off()

    api.set_port_profile_override.assert_awaited_once_with(
        TEST_SITE_ID, "AA-BB-CC-DD-EE-02", 1, enable=True
    )
    api.set_port_poe_mode.assert_awaited_once_with(
        TEST_SITE_ID, "AA-BB-CC-DD-EE-02", 1, poe_enabled=False
    )


@pytest.mark.asyncio
async def test_turn_on_api_error(hass: HomeAssistant) -> None:
    """Test turn_on raises HomeAssistantError on API failure."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_profile_override.side_effect = OmadaApiError("Profile override failed")

    with (
        patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()),
        pytest.raises(HomeAssistantError),
    ):
        await switch.async_turn_on()

    # PoE mode should NOT have been called since profile override failed.
    api.set_port_poe_mode.assert_not_awaited()


@pytest.mark.asyncio
async def test_turn_off_poe_mode_error(hass: HomeAssistant) -> None:
    """Test turn_off raises HomeAssistantError on PoE mode API error."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_poe_mode.side_effect = OmadaApiError("PoE mode failed")

    with (
        patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()),
        pytest.raises(HomeAssistantError),
    ):
        await switch.async_turn_off()

    # Profile override was called, but PoE mode failed.
    api.set_port_profile_override.assert_awaited_once()
    api.set_port_poe_mode.assert_awaited_once()


@pytest.mark.asyncio
async def test_turn_on_poe_permissions_error(hass: HomeAssistant) -> None:
    """Test PoE permissions error (-1007) raises HomeAssistantError."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_profile_override.side_effect = OmadaApiError(
        "No permission", error_code=-1007
    )

    with (
        patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()),
        pytest.raises(HomeAssistantError, match=r"^poe_permission_denied$"),
    ):
        await switch.async_turn_on()

    # PoE mode should NOT be called since profile override failed with permissions.
    api.set_port_poe_mode.assert_not_awaited()


@pytest.mark.asyncio
async def test_turn_off_poe_permissions_error_1005(hass: HomeAssistant) -> None:
    """Test PoE permissions error (-1005) raises HomeAssistantError."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_poe_mode.side_effect = OmadaApiError("Access denied", error_code=-1005)

    with (
        patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()),
        pytest.raises(HomeAssistantError, match=r"^poe_permission_denied$"),
    ):
        await switch.async_turn_off()

    # Profile override was called; PoE mode failed with permissions.
    api.set_port_profile_override.assert_awaited_once()
    api.set_port_poe_mode.assert_awaited_once()


# ---------------------------------------------------------------------------
# Port-object PATCH fallback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_off_falls_back_to_port_patch(hass: HomeAssistant) -> None:
    """Test -1001 from profile override falls back to the port PATCH."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_profile_override.side_effect = OmadaApiError(
        "Invalid request parameters", error_code=-1001
    )

    with patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()):
        await switch.async_turn_off()

    api.set_port_poe_via_port_patch.assert_awaited_once_with(
        TEST_SITE_ID, "AA-BB-CC-DD-EE-02", 1, poe_enabled=False
    )


@pytest.mark.asyncio
async def test_turn_on_falls_back_when_poe_mode_rejected(hass: HomeAssistant) -> None:
    """Test -1001 from the poe-mode endpoint falls back to the port PATCH."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_poe_mode.side_effect = OmadaApiError(
        "Invalid request parameters", error_code=-1001
    )

    with patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()):
        await switch.async_turn_on()

    api.set_port_poe_via_port_patch.assert_awaited_once_with(
        TEST_SITE_ID, "AA-BB-CC-DD-EE-02", 1, poe_enabled=True
    )


@pytest.mark.asyncio
async def test_turn_off_falls_back_when_override_reported_disabled(
    hass: HomeAssistant,
) -> None:
    """Test -39737 falls back to the PATCH, which also enables the override."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_poe_mode.side_effect = OmadaApiError(
        "Profile override setting is disabled", error_code=-39737
    )

    with patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()):
        await switch.async_turn_off()

    api.set_port_poe_via_port_patch.assert_awaited_once()


@pytest.mark.asyncio
async def test_permission_error_does_not_fall_back(hass: HomeAssistant) -> None:
    """Test a permissions error is reported instead of retried as a PATCH."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_profile_override.side_effect = OmadaApiError(
        "No permission", error_code=-1007
    )

    with (
        patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()),
        pytest.raises(HomeAssistantError, match=r"^poe_permission_denied$"),
    ):
        await switch.async_turn_off()

    api.set_port_poe_via_port_patch.assert_not_awaited()


@pytest.mark.asyncio
async def test_failing_fallback_raises(hass: HomeAssistant) -> None:
    """Test a failing PATCH fallback surfaces as a HomeAssistantError."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )
    api = switch.coordinator.api_client
    api.set_port_profile_override.side_effect = OmadaApiError(
        "Invalid request parameters", error_code=-1001
    )
    api.set_port_poe_via_port_patch.side_effect = OmadaApiError("General error")

    with (
        patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()),
        pytest.raises(HomeAssistantError, match=r"^poe_failed$"),
    ):
        await switch.async_turn_off()


@pytest.mark.asyncio
async def test_turn_on_refreshes_coordinator(hass: HomeAssistant) -> None:
    """Test that successful turn_on triggers coordinator refresh."""
    switch = _create_switch(
        hass, "AA-BB-CC-DD-EE-02_1", {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )

    with patch.object(
        switch.coordinator, "async_request_refresh", new=AsyncMock()
    ) as mock_refresh:
        await switch.async_turn_on()

    mock_refresh.assert_awaited_once()


@pytest.mark.asyncio
async def test_state_reflects_coordinator_update(hass: HomeAssistant) -> None:
    """Test that state changes when coordinator data changes."""
    poe_ports = {"AA-BB-CC-DD-EE-02_1": {**SAMPLE_PORT_ENABLED}}
    switch = _create_switch(hass, "AA-BB-CC-DD-EE-02_1", poe_ports)

    assert switch.is_on is True

    # Simulate coordinator update disabling PoE.
    switch.coordinator.data["poe_ports"]["AA-BB-CC-DD-EE-02_1"]["poe_enabled"] = False
    assert switch.is_on is False


# ===========================================================================
# OmadaClientBlockSwitch tests
# ===========================================================================

WIRELESS_MAC = "11-22-33-44-55-AA"
WIRED_MAC = "11-22-33-44-55-BB"


def _build_client_coordinator(
    hass: HomeAssistant,
    clients: dict[str, dict[str, Any]] | None = None,
) -> OmadaClientCoordinator:
    """Create a client coordinator with mock data."""
    coordinator = OmadaClientCoordinator(
        hass=hass,
        api_client=MagicMock(),
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
        selected_client_macs=[WIRELESS_MAC, WIRED_MAC],
    )
    coordinator.data = clients or {}
    coordinator.api_client.uses_v1_clients = False
    coordinator.api_client.block_client = AsyncMock()
    coordinator.api_client.unblock_client = AsyncMock()
    return coordinator


def _create_block_switch(
    hass: HomeAssistant,
    client_mac: str,
    clients: dict[str, dict[str, Any]],
) -> OmadaClientBlockSwitch:
    """Create an OmadaClientBlockSwitch entity."""
    coordinator = _build_client_coordinator(hass, clients)
    return OmadaClientBlockSwitch(coordinator=coordinator, client_mac=client_mac)


async def test_block_switch_unique_id(hass: HomeAssistant) -> None:
    """Test block switch unique ID format."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    assert switch.unique_id == f"omada_open_api_{WIRELESS_MAC}_block"


async def test_block_switch_name(hass: HomeAssistant) -> None:
    """Test block switch name includes client name."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    assert switch.translation_key == "network_access"


async def test_block_switch_is_on_not_blocked(hass: HomeAssistant) -> None:
    """Test switch is ON when client is NOT blocked."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    assert switch.is_on is True


async def test_block_switch_is_on_blocked(hass: HomeAssistant) -> None:
    """Test switch is OFF when client IS blocked."""
    raw = dict(SAMPLE_CLIENT_WIRELESS)
    raw["blocked"] = True
    data = process_client(raw)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    assert switch.is_on is False


async def test_block_switch_is_on_missing(hass: HomeAssistant) -> None:
    """Test switch returns None when client missing."""
    switch = _create_block_switch(hass, WIRELESS_MAC, {})
    assert switch.is_on is None


async def test_block_switch_available(hass: HomeAssistant) -> None:
    """Test switch available when client exists."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    assert switch.available is True


async def test_block_switch_unavailable_missing(hass: HomeAssistant) -> None:
    """Test switch unavailable when client missing."""
    switch = _create_block_switch(hass, WIRELESS_MAC, {})
    assert switch.available is False


async def test_block_switch_available_when_blocked(hass: HomeAssistant) -> None:
    """Test switch remains available when client is blocked (issue #4).

    When a client is blocked, the coordinator should still include it in data
    (fetched with scope=0), so the switch stays available for unblocking.
    """
    raw = dict(SAMPLE_CLIENT_WIRELESS)
    raw["blocked"] = True
    raw["active"] = False
    data = process_client(raw)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    assert switch.available is True
    assert switch.is_on is False


async def test_block_switch_unavailable_coordinator_failure(
    hass: HomeAssistant,
) -> None:
    """Test switch unavailable on coordinator failure."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    switch.coordinator.last_update_success = False
    assert switch.available is False


async def test_block_switch_turn_off_blocks(hass: HomeAssistant) -> None:
    """Test turning switch OFF blocks the client."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: data})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)

    with patch.object(
        switch.coordinator, "async_request_refresh", new=AsyncMock()
    ) as mock_refresh:
        await switch.async_turn_off()

    coordinator.api_client.block_client.assert_called_once_with(
        TEST_SITE_ID, WIRELESS_MAC
    )
    mock_refresh.assert_awaited_once()


async def test_block_switch_turn_on_unblocks(hass: HomeAssistant) -> None:
    """Test turning switch ON unblocks the client."""
    raw = dict(SAMPLE_CLIENT_WIRELESS)
    raw["blocked"] = True
    data = process_client(raw)
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: data})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)

    with patch.object(
        switch.coordinator, "async_request_refresh", new=AsyncMock()
    ) as mock_refresh:
        await switch.async_turn_on()

    coordinator.api_client.unblock_client.assert_called_once_with(
        TEST_SITE_ID, WIRELESS_MAC
    )
    mock_refresh.assert_awaited_once()


async def test_block_switch_turn_off_api_error(hass: HomeAssistant) -> None:
    """Test block switch raises HomeAssistantError on API error."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: data})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)
    coordinator.api_client.block_client.side_effect = OmadaApiError("fail")
    with pytest.raises(HomeAssistantError):
        await switch.async_turn_off()


async def test_block_switch_turn_on_api_error(hass: HomeAssistant) -> None:
    """Test unblock switch raises HomeAssistantError on API error."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: data})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)
    coordinator.api_client.unblock_client.side_effect = OmadaApiError("fail")
    with pytest.raises(HomeAssistantError):
        await switch.async_turn_on()


async def test_block_switch_device_info(hass: HomeAssistant) -> None:
    """Test block switch device info."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    info = switch.device_info
    assert info is not None
    assert info["identifiers"] == {("omada_open_api", WIRELESS_MAC)}


async def test_block_switch_stays_controllable_after_blocking(
    hass: HomeAssistant,
) -> None:
    """A client blocked from HA stays available (off) once the controller drops it.

    Controllers on the v1 clients endpoint (no v2, e.g. 5.15) only list
    online clients, so a blocked client vanishes from the coordinator data.
    The switch must still be available so the client can be unblocked.
    """
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: data})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)

    with (
        patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()),
        patch.object(switch, "async_write_ha_state"),
    ):
        await switch.async_turn_off()

    coordinator.data = {}
    assert switch.available is True
    assert switch.is_on is False


async def test_block_switch_remembers_block_seen_on_controller(
    hass: HomeAssistant,
) -> None:
    """A client the controller reported as blocked stays off when it disappears."""
    raw = dict(SAMPLE_CLIENT_WIRELESS)
    raw["blocked"] = True
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: process_client(raw)})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)

    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()
        coordinator.data = {}
        switch._handle_coordinator_update()

    assert switch.available is True
    assert switch.is_on is False


async def test_block_switch_unblock_hidden_client(hass: HomeAssistant) -> None:
    """Unblocking a hidden blocked client calls the API and forgets the block."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: data})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)

    with (
        patch.object(switch.coordinator, "async_request_refresh", new=AsyncMock()),
        patch.object(switch, "async_write_ha_state"),
    ):
        await switch.async_turn_off()
        coordinator.data = {}
        await switch.async_turn_on()

    coordinator.api_client.unblock_client.assert_called_once_with(
        TEST_SITE_ID, WIRELESS_MAC
    )
    # Unblocked and still offline: unavailable again, like any offline client.
    assert switch.available is False
    assert switch.is_on is None


async def test_block_switch_turn_off_api_error_keeps_unblocked(
    hass: HomeAssistant,
) -> None:
    """A failed block doesn't make a vanished client look blocked."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: data})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)
    coordinator.api_client.block_client.side_effect = OmadaApiError("fail")
    with pytest.raises(HomeAssistantError):
        await switch.async_turn_off()
    coordinator.data = {}
    assert switch.available is False


@pytest.mark.parametrize(
    ("last_state", "expected_available", "expected_is_on"),
    [("off", True, False), ("on", False, None), ("unavailable", False, None)],
)
async def test_block_switch_restores_block_after_restart(
    hass: HomeAssistant,
    last_state: str,
    expected_available: bool,
    expected_is_on: bool | None,
) -> None:
    """After a restart a hidden client last seen blocked is still shown blocked."""
    switch = _create_block_switch(hass, WIRELESS_MAC, {})
    switch.hass = hass
    switch.entity_id = "switch.client_network_access"

    with patch.object(
        switch,
        "async_get_last_state",
        new=AsyncMock(return_value=State(switch.entity_id, last_state)),
    ):
        await switch.async_added_to_hass()

    assert switch.available is expected_available
    assert switch.is_on is expected_is_on


async def test_block_switch_restore_ignored_when_client_listed(
    hass: HomeAssistant,
) -> None:
    """Live controller data wins over a restored state."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    switch.hass = hass
    switch.entity_id = "switch.client_network_access"

    with patch.object(
        switch,
        "async_get_last_state",
        new=AsyncMock(return_value=State(switch.entity_id, "off")),
    ):
        await switch.async_added_to_hass()

    assert switch.is_on is True


async def test_block_switch_unblocked_in_app_then_hidden_is_unavailable(
    hass: HomeAssistant,
) -> None:
    """A block lifted on the controller is forgotten, so a later absence means offline."""
    raw = dict(SAMPLE_CLIENT_WIRELESS)
    raw["blocked"] = True
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: process_client(raw)})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)

    with patch.object(switch, "async_write_ha_state"):
        # Unblocked in the Omada app while online: listed again, not blocked.
        coordinator.data = {WIRELESS_MAC: process_client(SAMPLE_CLIENT_WIRELESS)}
        switch._handle_coordinator_update()
        assert switch.is_on is True
        # Then it goes offline.
        coordinator.data = {}
        switch._handle_coordinator_update()

    assert switch.available is False
    assert switch.is_on is None


async def test_block_switch_restore_ignored_then_client_offline(
    hass: HomeAssistant,
) -> None:
    """A restored off is ignored while the client is listed unblocked, also once it leaves."""
    data = process_client(SAMPLE_CLIENT_WIRELESS)
    switch = _create_block_switch(hass, WIRELESS_MAC, {WIRELESS_MAC: data})
    switch.hass = hass
    switch.entity_id = "switch.client_network_access"

    with patch.object(
        switch,
        "async_get_last_state",
        new=AsyncMock(return_value=State(switch.entity_id, "off")),
    ):
        await switch.async_added_to_hass()

    switch.coordinator.data = {}
    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()

    assert switch.available is False
    assert switch.is_on is None


async def test_block_switch_blocked_at_creation_then_hidden(
    hass: HomeAssistant,
) -> None:
    """A client already blocked when the switch is created stays off once hidden."""
    raw = dict(SAMPLE_CLIENT_WIRELESS)
    raw["blocked"] = True
    coordinator = _build_client_coordinator(hass, {WIRELESS_MAC: process_client(raw)})
    switch = OmadaClientBlockSwitch(coordinator=coordinator, client_mac=WIRELESS_MAC)

    coordinator.data = {}
    with patch.object(switch, "async_write_ha_state"):
        switch._handle_coordinator_update()

    assert switch.available is True
    assert switch.is_on is False


# ===========================================================================
# OmadaLedSwitch tests
# ===========================================================================


def _create_led_switch(
    hass: HomeAssistant, site_led_enabled: bool | None = None
) -> OmadaLedSwitch:
    """Create an OmadaLedSwitch backed by coordinator data."""
    coordinator = OmadaSiteCoordinator(
        hass=hass,
        api_client=MagicMock(),
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
    )
    coordinator.data = {
        "devices": {},
        "poe_budget": {},
        "poe_ports": {},
        "site_id": TEST_SITE_ID,
        "site_name": TEST_SITE_NAME,
        "site_led_enabled": site_led_enabled,
    }
    coordinator.api_client.set_led_setting = AsyncMock(return_value={})
    return OmadaLedSwitch(coordinator)


async def test_led_switch_unique_id(hass: HomeAssistant) -> None:
    """Test LED switch unique ID format."""
    switch = _create_led_switch(hass)
    assert switch.unique_id == f"omada_open_api_{TEST_SITE_ID}_led"


async def test_led_switch_name(hass: HomeAssistant) -> None:
    """The site device supplies the site name; the entity is just "LED"."""
    switch = _create_led_switch(hass)
    assert switch.translation_key == "led"
    assert not switch.translation_placeholders


async def test_led_switch_belongs_to_site_device(hass: HomeAssistant) -> None:
    """The site LED switch is attached to the site device (GH #127)."""
    switch = _create_led_switch(hass)
    assert switch.device_info is not None
    assert switch.device_info["identifiers"] == {(DOMAIN, f"site_{TEST_SITE_ID}")}


async def test_led_switch_is_on_unknown_without_data(hass: HomeAssistant) -> None:
    """Test LED switch is_on is None when the setting could not be read."""
    switch = _create_led_switch(hass)
    assert switch.is_on is None


@pytest.mark.parametrize("enabled", [True, False])
async def test_led_switch_is_on_from_coordinator(
    hass: HomeAssistant, enabled: bool
) -> None:
    """Test LED switch reflects the site LED setting from coordinator data."""
    switch = _create_led_switch(hass, site_led_enabled=enabled)
    assert switch.is_on is enabled


async def test_led_switch_available(hass: HomeAssistant) -> None:
    """Test LED switch available when coordinator is healthy."""
    switch = _create_led_switch(hass)
    assert switch.available is True


async def test_led_switch_unavailable(hass: HomeAssistant) -> None:
    """Test LED switch unavailable on coordinator failure."""
    switch = _create_led_switch(hass)
    switch.coordinator.last_update_success = False
    assert switch.available is False


async def test_led_switch_turn_on(hass: HomeAssistant) -> None:
    """Test turning LED switch ON calls set_led_setting(enable=True)."""
    switch = _create_led_switch(hass, site_led_enabled=False)
    switch.hass = hass
    with patch.object(switch, "async_write_ha_state"):
        await switch.async_turn_on()
    switch.coordinator.api_client.set_led_setting.assert_called_once_with(
        TEST_SITE_ID, enable=True
    )
    assert switch.is_on is True


async def test_led_switch_turn_off(hass: HomeAssistant) -> None:
    """Test turning LED switch OFF calls set_led_setting(enable=False)."""
    switch = _create_led_switch(hass, site_led_enabled=True)
    switch.hass = hass
    with patch.object(switch, "async_write_ha_state"):
        await switch.async_turn_off()
    switch.coordinator.api_client.set_led_setting.assert_called_once_with(
        TEST_SITE_ID, enable=False
    )
    assert switch.is_on is False


async def test_led_switch_turn_on_api_error(hass: HomeAssistant) -> None:
    """Test LED switch raises HomeAssistantError on turn on error."""
    switch = _create_led_switch(hass)
    switch.coordinator.api_client.set_led_setting.side_effect = OmadaApiError("fail")
    with pytest.raises(HomeAssistantError):
        await switch.async_turn_on()
    assert switch.is_on is None


async def test_led_switch_turn_off_api_error(hass: HomeAssistant) -> None:
    """Test LED switch raises HomeAssistantError on turn off error."""
    switch = _create_led_switch(hass)
    switch.coordinator.api_client.set_led_setting.side_effect = OmadaApiError("fail")
    with pytest.raises(HomeAssistantError):
        await switch.async_turn_off()
    assert switch.is_on is None


@pytest.mark.parametrize(
    ("side_effect", "expected"),
    [
        ({"enable": False}, False),
        ({"enable": True}, True),
        (OmadaApiError("fail"), None),
    ],
)
async def test_site_coordinator_fetches_site_led(
    hass: HomeAssistant, mock_api_client: MagicMock, side_effect: Any, expected: Any
) -> None:
    """Test the site coordinator stores the site LED setting (issue #113)."""
    if isinstance(side_effect, Exception):
        mock_api_client.get_led_setting = AsyncMock(side_effect=side_effect)
    else:
        mock_api_client.get_led_setting = AsyncMock(return_value=side_effect)
    coordinator = OmadaSiteCoordinator(
        hass=hass,
        api_client=mock_api_client,
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
    )

    data = await coordinator._async_update_data()

    assert data["site_led_enabled"] is expected
    mock_api_client.get_led_setting.assert_called_once_with(TEST_SITE_ID)


def _create_ap_led_switch(hass: HomeAssistant) -> OmadaApLedSwitch:
    """Create an AP LED switch backed by a single AP device payload."""
    coordinator = OmadaSiteCoordinator(
        hass=hass,
        api_client=MagicMock(),
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
    )
    coordinator.data = {
        "devices": {
            "AA-BB-CC-DD-EE-01": {
                "type": "ap",
                "mac": "AA-BB-CC-DD-EE-01",
                "name": "Office AP",
                "led_setting": 1,
            }
        },
        "poe_budget": {},
        "poe_ports": {},
        "site_id": TEST_SITE_ID,
        "site_name": TEST_SITE_NAME,
    }
    coordinator.api_client.set_ap_led_setting = AsyncMock(return_value={})
    return OmadaApLedSwitch(
        coordinator=coordinator,
        ap_mac="AA-BB-CC-DD-EE-01",
        ap_name="Office AP",
    )


async def test_ap_led_switch_is_on(hass: HomeAssistant) -> None:
    """Test AP LED switch state from led_setting value."""
    switch = _create_ap_led_switch(hass)
    assert switch.is_on is True


async def test_ap_led_switch_turn_off(hass: HomeAssistant) -> None:
    """Test turning AP LED switch off calls API with ledSetting=0."""
    switch = _create_ap_led_switch(hass)
    switch.hass = hass
    with patch.object(switch, "async_write_ha_state"):
        await switch.async_turn_off()
    switch.coordinator.api_client.set_ap_led_setting.assert_called_once_with(
        TEST_SITE_ID,
        "AA-BB-CC-DD-EE-01",
        led_setting=0,
    )


async def test_ap_led_switch_turn_on(hass: HomeAssistant) -> None:
    """Test turning AP LED switch on calls API with ledSetting=1."""
    switch = _create_ap_led_switch(hass)
    switch.hass = hass
    with patch.object(switch, "async_write_ha_state"):
        await switch.async_turn_on()
    switch.coordinator.api_client.set_ap_led_setting.assert_called_once_with(
        TEST_SITE_ID,
        "AA-BB-CC-DD-EE-01",
        led_setting=1,
    )
    assert switch.is_on is True


async def test_ap_led_switch_turn_on_api_error(hass: HomeAssistant) -> None:
    """Test AP LED switch raises HomeAssistantError on turn-on API failure."""
    switch = _create_ap_led_switch(hass)
    switch.coordinator.api_client.set_ap_led_setting.side_effect = OmadaApiError("fail")
    with pytest.raises(HomeAssistantError):
        await switch.async_turn_on()


async def test_ap_led_switch_turn_off_api_error(hass: HomeAssistant) -> None:
    """Test AP LED switch raises HomeAssistantError on turn-off API failure."""
    switch = _create_ap_led_switch(hass)
    switch.coordinator.api_client.set_ap_led_setting.side_effect = OmadaApiError("fail")
    with pytest.raises(HomeAssistantError):
        await switch.async_turn_off()


async def test_setup_entry_creates_ap_led_switch(hass: HomeAssistant) -> None:
    """Test switch setup creates AP LED switch entities for AP devices."""
    coordinator = OmadaSiteCoordinator(
        hass=hass,
        api_client=MagicMock(),
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
    )
    coordinator.data = {
        "devices": {
            "AA-BB-CC-DD-EE-01": {
                "type": "ap",
                "mac": "AA-BB-CC-DD-EE-01",
                "name": "Office AP",
                "led_setting": 1,
            }
        },
        "poe_ports": {},
        "poe_budget": {},
        "site_id": TEST_SITE_ID,
        "site_name": TEST_SITE_NAME,
    }

    entry = MagicMock()
    entry.runtime_data = MagicMock()
    entry.runtime_data.coordinators = {TEST_SITE_ID: coordinator}
    entry.runtime_data.client_coordinators = []
    entry.runtime_data.site_devices = {TEST_SITE_ID: object()}
    entry.runtime_data.has_write_access = True

    added_entities: list = []

    def capture_entities(entities: list) -> None:
        added_entities.extend(entities)

    await async_setup_entry(hass, entry, capture_entities)

    assert any(isinstance(e, OmadaApLedSwitch) for e in added_entities)
    entry.async_on_unload.call_args.args[0]()


# ---------------------------------------------------------------------------
# LED-probe denied access should not hide non-LED control entities
# ---------------------------------------------------------------------------


async def test_setup_entry_led_probe_denied_still_creates_poe(
    hass: HomeAssistant,
) -> None:
    """Test that LED probe denial still allows PoE switch creation."""
    coordinator = OmadaSiteCoordinator(
        hass=hass,
        api_client=MagicMock(),
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
    )
    coordinator.data = _build_coordinator_data(
        {"AA-BB-CC-DD-EE-02_1": SAMPLE_PORT_ENABLED}
    )

    entry = MagicMock()
    entry.runtime_data = MagicMock()
    entry.runtime_data.coordinators = {TEST_SITE_ID: coordinator}
    entry.runtime_data.client_coordinators = []
    entry.runtime_data.has_write_access = False

    added_entities: list = []

    def capture_entities(entities: list) -> None:
        added_entities.extend(entities)

    await async_setup_entry(hass, entry, capture_entities)

    # LED switch should stay hidden, but PoE controls should remain available.
    assert any(isinstance(e, OmadaPoeSwitch) for e in added_entities)
    assert not any(isinstance(e, OmadaLedSwitch) for e in added_entities)
    entry.async_on_unload.call_args.args[0]()


# ---------------------------------------------------------------------------
# Dynamic SSID and per-AP SSID switch discovery
# ---------------------------------------------------------------------------

AP_MAC = "AA-BB-CC-DD-EE-01"


def _ssid_setup_entry(
    hass: HomeAssistant, *, site_known: bool
) -> tuple[MagicMock, OmadaSiteCoordinator]:
    """Build an entry whose site coordinator reports SSIDs and AP overrides."""
    coordinator = OmadaSiteCoordinator(
        hass=hass,
        api_client=MagicMock(),
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
    )
    coordinator.data = {
        "devices": {AP_MAC: {"type": "ap", "mac": AP_MAC, "name": "Office AP"}},
        "poe_ports": {},
        "ssids": [
            {"ssidId": "s1", "wlanId": "w1", "ssidName": "Home"},
            {"ssidId": "s2", "ssidName": "No WLAN"},
        ],
        "ap_ssid_overrides": {
            AP_MAC: {
                "ssidOverrides": [
                    {"ssidEntryId": 1, "ssidName": "Home", "ssidEnable": True},
                    {"ssidName": "No entry id"},
                ]
            }
        },
        "site_id": TEST_SITE_ID,
        "site_name": TEST_SITE_NAME,
    }
    entry = MagicMock()
    entry.runtime_data = MagicMock()
    entry.runtime_data.coordinators = {TEST_SITE_ID: coordinator}
    entry.runtime_data.client_coordinators = []
    entry.runtime_data.site_devices = {TEST_SITE_ID: object()} if site_known else {}
    entry.runtime_data.has_write_access = False
    return entry, coordinator


async def test_setup_entry_creates_ssid_switches_once(hass: HomeAssistant) -> None:
    """Valid SSIDs and AP overrides get one switch each, also across updates."""
    entry, _coordinator = _ssid_setup_entry(hass, site_known=True)
    added: list = []

    await async_setup_entry(hass, entry, added.extend)
    # A coordinator update must not add the same switches again.
    entry.async_on_unload.call_args_list[0].args[0]()

    assert len([e for e in added if isinstance(e, OmadaSsidSwitch)]) == 1
    assert len([e for e in added if isinstance(e, OmadaApSsidSwitch)]) == 1


async def test_setup_entry_skips_ssids_without_site_device(
    hass: HomeAssistant,
) -> None:
    """Site SSID switches wait until the site device exists."""
    entry, _coordinator = _ssid_setup_entry(hass, site_known=False)
    added: list = []

    await async_setup_entry(hass, entry, added.extend)

    assert not any(isinstance(e, OmadaSsidSwitch) for e in added)
    assert any(isinstance(e, OmadaApSsidSwitch) for e in added)
