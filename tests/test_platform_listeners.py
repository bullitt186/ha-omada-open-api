"""Tests for coordinator listener and unload registration in platform setup.

Every platform adds entities for data that appears after setup by listening to
its coordinators (Home Assistant `DataUpdateCoordinator.async_add_listener`)
and hands the returned unsubscribe callback to `entry.async_on_unload`, so that
unloading the config entry stops the discovery. These tests drive real
coordinators: data present at setup creates entities, data added by a later
coordinator update creates entities for the new item, and once the entry's
unload callbacks ran, a further update creates nothing.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import MagicMock

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
import pytest

from custom_components.omada_open_api import (
    binary_sensor,
    button,
    device_tracker,
    sensor,
    switch,
    update,
)
from custom_components.omada_open_api.coordinator import (
    OmadaAppTrafficCoordinator,
    OmadaClientCoordinator,
    OmadaDeviceStatsCoordinator,
    OmadaSiteCoordinator,
)

SITE_ID = "site_1"
MAC_A = "AA-BB-CC-DD-EE-01"
MAC_B = "AA-BB-CC-DD-EE-02"
MAC_C = "AA-BB-CC-DD-EE-03"

SetupFn = Callable[[HomeAssistant, Any, Any], Awaitable[None]]


def _site_coordinator(hass: HomeAssistant) -> OmadaSiteCoordinator:
    coordinator = OmadaSiteCoordinator(
        hass=hass, api_client=MagicMock(), site_id=SITE_ID, site_name="Home"
    )
    coordinator.data = {"devices": {}, "poe_ports": {}}
    return coordinator


def _client_coordinator(hass: HomeAssistant) -> OmadaClientCoordinator:
    coordinator = OmadaClientCoordinator(
        hass=hass,
        api_client=MagicMock(),
        site_id=SITE_ID,
        site_name="Home",
        selected_client_macs=[MAC_A, MAC_B, MAC_C],
    )
    coordinator.data = {}
    return coordinator


def _entry(
    site: OmadaSiteCoordinator | None = None,
    clients: OmadaClientCoordinator | None = None,
    app_traffic: OmadaAppTrafficCoordinator | None = None,
    device_stats: OmadaDeviceStatsCoordinator | None = None,
) -> tuple[MagicMock, list[Callable[[], None]]]:
    """Build a config entry whose async_on_unload collects the callbacks."""
    entry = MagicMock()
    entry.entry_id = "listener_test_entry"
    entry.options = {}
    rd = entry.runtime_data
    rd.coordinators = {SITE_ID: site} if site else {}
    rd.client_coordinators = [clients] if clients else []
    rd.app_traffic_coordinators = [app_traffic] if app_traffic else []
    rd.device_stats_coordinators = [device_stats] if device_stats else []
    rd.wan_speed_test_coordinators = {}
    rd.threat_heatmap_coordinators = {}
    rd.site_devices = {}
    rd.has_write_access = False
    unload_callbacks: list[Callable[[], None]] = []
    entry.async_on_unload.side_effect = unload_callbacks.append
    return entry, unload_callbacks


def _for_mac(entities: list[Any], mac: str) -> list[Any]:
    return [entity for entity in entities if mac in str(entity.unique_id)]


async def _assert_listener_lifecycle(
    hass: HomeAssistant,
    setup: SetupFn,
    coordinator: DataUpdateCoordinator[Any],
    entry: MagicMock,
    unload_callbacks: list[Callable[[], None]],
    add_item: Callable[[str], None],
) -> None:
    """Check initial discovery, discovery on update, and release on unload."""
    add_item(MAC_A)
    added: list[Any] = []

    await setup(hass, entry, added.extend)

    # Data present at setup is discovered right away.
    assert _for_mac(added, MAC_A)
    assert not _for_mac(added, MAC_B)

    # A coordinator update reaches the platform through its listener.
    count_before_update = len(added)
    add_item(MAC_B)
    coordinator.async_update_listeners()
    new_entities = added[count_before_update:]
    assert new_entities
    assert new_entities == _for_mac(new_entities, MAC_B)

    # Unloading the entry removes the listener: later data creates nothing.
    assert unload_callbacks
    for unsubscribe in unload_callbacks:
        unsubscribe()
    count_after_unload = len(added)
    add_item(MAC_C)
    coordinator.async_update_listeners()
    assert len(added) == count_after_unload


def _add_device(coordinator: OmadaSiteCoordinator) -> Callable[[str], None]:
    def add(mac: str) -> None:
        coordinator.data["devices"][mac] = {"mac": mac, "type": "ap", "name": mac}

    return add


def _add_poe_port(coordinator: OmadaSiteCoordinator) -> Callable[[str], None]:
    def add(mac: str) -> None:
        coordinator.data["poe_ports"][f"{mac}_1"] = {
            "switch_mac": mac,
            "port": 1,
            "port_name": "Port 1",
            "poe_enabled": True,
        }

    return add


def _add_wireless_client(coordinator: OmadaClientCoordinator) -> Callable[[str], None]:
    def add(mac: str) -> None:
        coordinator.data[mac] = {
            "mac": mac,
            "name": mac,
            "wireless": True,
            "active": True,
        }

    return add


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(button.async_setup_entry, id="button"),
        pytest.param(update.async_setup_entry, id="update"),
        pytest.param(binary_sensor.async_setup_entry, id="binary_sensor"),
        pytest.param(sensor.async_setup_entry, id="sensor"),
    ],
)
async def test_site_device_listener_lifecycle(
    hass: HomeAssistant, setup: SetupFn
) -> None:
    """New site devices get entities until the entry unloads."""
    coordinator = _site_coordinator(hass)
    entry, unload_callbacks = _entry(site=coordinator)

    await _assert_listener_lifecycle(
        hass, setup, coordinator, entry, unload_callbacks, _add_device(coordinator)
    )


async def test_device_tracker_site_device_listener_lifecycle(
    hass: HomeAssistant,
) -> None:
    """New site devices get device trackers until the entry unloads."""
    coordinator = _site_coordinator(hass)
    entry, unload_callbacks = _entry(site=coordinator)

    await _assert_listener_lifecycle(
        hass,
        device_tracker.async_setup_entry,
        coordinator,
        entry,
        unload_callbacks,
        _add_device(coordinator),
    )


async def test_switch_poe_port_listener_lifecycle(hass: HomeAssistant) -> None:
    """New PoE ports get switches until the entry unloads."""
    coordinator = _site_coordinator(hass)
    entry, unload_callbacks = _entry(site=coordinator)

    await _assert_listener_lifecycle(
        hass,
        switch.async_setup_entry,
        coordinator,
        entry,
        unload_callbacks,
        _add_poe_port(coordinator),
    )


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param(button.async_setup_entry, id="button"),
        pytest.param(switch.async_setup_entry, id="switch"),
        pytest.param(binary_sensor.async_setup_entry, id="binary_sensor"),
        pytest.param(device_tracker.async_setup_entry, id="device_tracker"),
        pytest.param(sensor.async_setup_entry, id="sensor"),
    ],
)
async def test_client_listener_lifecycle(hass: HomeAssistant, setup: SetupFn) -> None:
    """New selected clients get entities until the entry unloads."""
    coordinator = _client_coordinator(hass)
    entry, unload_callbacks = _entry(clients=coordinator)

    await _assert_listener_lifecycle(
        hass,
        setup,
        coordinator,
        entry,
        unload_callbacks,
        _add_wireless_client(coordinator),
    )


async def test_sensor_app_traffic_listener_lifecycle(hass: HomeAssistant) -> None:
    """New client application traffic gets sensors until the entry unloads."""
    coordinator = OmadaAppTrafficCoordinator(
        hass=hass,
        api_client=MagicMock(),
        site_id=SITE_ID,
        site_name="Home",
        selected_client_macs=[MAC_A, MAC_B, MAC_C],
        selected_app_ids=["42"],
    )
    coordinator.data = {}
    entry, unload_callbacks = _entry(app_traffic=coordinator)

    def add_app_traffic(mac: str) -> None:
        coordinator.data[mac] = {"42": {"app_name": "Video", "upload": 1}}

    await _assert_listener_lifecycle(
        hass,
        sensor.async_setup_entry,
        coordinator,
        entry,
        unload_callbacks,
        add_app_traffic,
    )


async def test_sensor_device_traffic_listener_lifecycle(hass: HomeAssistant) -> None:
    """New devices with daily traffic get sensors until the entry unloads."""
    coordinator = OmadaDeviceStatsCoordinator(
        hass=hass, api_client=MagicMock(), site_coordinator=_site_coordinator(hass)
    )
    coordinator.data = {}
    entry, unload_callbacks = _entry(device_stats=coordinator)

    def add_device_stats(mac: str) -> None:
        coordinator.data[mac] = {"tx": 1, "rx": 2}

    await _assert_listener_lifecycle(
        hass,
        sensor.async_setup_entry,
        coordinator,
        entry,
        unload_callbacks,
        add_device_stats,
    )
