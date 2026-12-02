"""Tests for the details of button presses and their errors.

A failed press raises a translated `HomeAssistantError`; Home Assistant shows
the message from the integration's `exceptions` translations, so the
translation domain, key and placeholders decide what the user reads. The
expected keys and placeholders are those defined in `strings.json`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.omada_open_api.api import OmadaApiError
from custom_components.omada_open_api.button import (
    OmadaClientReconnectButton,
    OmadaDeviceLocateButton,
    OmadaDeviceRebootButton,
    OmadaWanSpeedTestButton,
    OmadaWlanOptimizationButton,
)

DOMAIN = "omada_open_api"
SITE_ID = "site_1"
SITE_NAME = "Home"
DEVICE_MAC = "AA-BB-CC-DD-EE-01"
CLIENT_MAC = "11-22-33-44-55-AA"
GATEWAY_MAC = "AA-BB-CC-DD-EE-FF"


def _coordinator(api_method: str) -> MagicMock:
    coordinator = MagicMock()
    coordinator.site_id = SITE_ID
    coordinator.entry_site_id = SITE_ID
    coordinator.site_name = SITE_NAME
    coordinator.gateway_mac = GATEWAY_MAC
    coordinator.data = {"devices": {DEVICE_MAC: {"mac": DEVICE_MAC}}}
    coordinator.async_request_refresh = AsyncMock()
    setattr(
        coordinator.api_client,
        api_method,
        AsyncMock(side_effect=OmadaApiError("failed")),
    )
    return coordinator


def _wan_button(coordinator: Any) -> OmadaWanSpeedTestButton:
    return OmadaWanSpeedTestButton(
        coordinator=coordinator,
        gateway_mac=GATEWAY_MAC,
        port_id="1",
        port_uuid="1_port-uuid",
        port_name="WAN1",
    )


@pytest.mark.parametrize(
    ("api_method", "build", "key", "placeholders"),
    [
        pytest.param(
            "reboot_device",
            lambda c: OmadaDeviceRebootButton(c, DEVICE_MAC),
            "reboot_failed",
            {"mac": DEVICE_MAC},
            id="reboot",
        ),
        pytest.param(
            "reconnect_client",
            lambda c: OmadaClientReconnectButton(c, CLIENT_MAC),
            "reconnect_failed",
            {"mac": CLIENT_MAC},
            id="reconnect",
        ),
        pytest.param(
            "start_wlan_optimization",
            OmadaWlanOptimizationButton,
            "wlan_optimization_failed",
            {"site": SITE_NAME},
            id="wlan_optimization",
        ),
        pytest.param(
            "locate_device",
            lambda c: OmadaDeviceLocateButton(c, DEVICE_MAC),
            "locate_failed",
            {"mac": DEVICE_MAC},
            id="locate",
        ),
        pytest.param(
            "trigger_gateway_wan_speed_test",
            _wan_button,
            "wan_speed_test_failed",
            None,
            id="wan_speed_test",
        ),
    ],
)
async def test_failed_press_raises_translated_error(
    api_method: str,
    build: Callable[[Any], Any],
    key: str,
    placeholders: dict[str, str] | None,
) -> None:
    """A failed press names the translation that tells the user what failed."""
    button = build(_coordinator(api_method))

    with pytest.raises(HomeAssistantError) as err:
        await button.async_press()

    assert err.value.translation_domain == DOMAIN
    assert err.value.translation_key == key
    assert err.value.translation_placeholders == placeholders
    assert isinstance(err.value.__cause__, OmadaApiError)


async def test_failed_wan_speed_test_does_not_refresh() -> None:
    """A speed test that could not start does not request a result refresh."""
    coordinator = _coordinator("trigger_gateway_wan_speed_test")

    with pytest.raises(HomeAssistantError):
        await _wan_button(coordinator).async_press()

    coordinator.async_request_refresh.assert_not_awaited()


def test_wan_speed_test_button_identity() -> None:
    """The button is named after its WAN port and belongs to the gateway."""
    button = _wan_button(MagicMock())

    assert button.unique_id == f"{GATEWAY_MAC}_1_wan_speed_test"
    assert button.translation_key == "wan_speed_test"
    assert button.translation_placeholders == {"port_name": "WAN1"}
    assert button.device_info == {"identifiers": {(DOMAIN, GATEWAY_MAC)}}
