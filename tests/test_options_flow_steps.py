"""Tests for the form-only steps of the options flow.

Each step shows a form whose defaults are the saved options (or the defaults
documented in the README's Options tables), and saving it writes exactly the
submitted values while keeping every other option. Ranges follow the same
tables. The expected values here are copied from the README, not from the
implementation.
"""

from __future__ import annotations

import datetime as dt
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omada_open_api.const import (
    CONF_ACCESS_TOKEN,
    CONF_API_URL,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_OMADA_ID,
    CONF_REFRESH_TOKEN,
    CONF_SELECTED_SITES,
    CONF_TOKEN_EXPIRES_AT,
    DOMAIN,
)

# Step -> {option key: README default}.
STEP_DEFAULTS: dict[str, dict[str, Any]] = {
    "device_entity_settings": {
        "enable_device_bandwidth_sensors": True,
        "enable_device_client_count_sensors": True,
        "enable_device_diagnostic_sensors": True,
        "enable_device_radio_utilization_sensors": True,
    },
    "client_entity_settings": {
        "enable_client_bandwidth_sensors": True,
        "enable_client_signal_sensors": True,
        "enable_client_block_switch": True,
        "enable_client_reconnect_button": True,
    },
    "site_entity_settings": {
        "enable_threat_heatmap_sensors": True,
        "enable_ssid_password_sensors": False,
    },
    "gateway_entity_settings": {
        "enable_vpn_sensors": True,
        "enable_wan_speed_test": True,
        "enable_gateway_acl_switches": False,
    },
    "update_intervals": {
        "device_scan_interval": 60,
        "client_scan_interval": 30,
        "app_scan_interval": 300,
        "acl_scan_interval": 60,
    },
    "tracker_settings": {
        "disconnect_timeout": 0,
        "auto_discover_client_trackers": False,
        "auto_discovery_retention_days": 30,
        "auto_discovery_ssids": [],
        "auto_discovery_include_wired": True,
        "auto_discovery_exclude_guests": True,
        "auto_discovery_exclude_local_macs": True,
        "auto_discovery_require_name": False,
        "auto_discovery_excluded_clients": [],
        "auto_discovery_signal_attributes": True,
    },
}

# Step -> values that differ from every default, used as saved and submitted.
STEP_CHANGED: dict[str, dict[str, Any]] = {
    "device_entity_settings": dict.fromkeys(
        STEP_DEFAULTS["device_entity_settings"], False
    ),
    "client_entity_settings": dict.fromkeys(
        STEP_DEFAULTS["client_entity_settings"], False
    ),
    "site_entity_settings": {
        "enable_threat_heatmap_sensors": False,
        "enable_ssid_password_sensors": True,
    },
    "gateway_entity_settings": {
        "enable_vpn_sensors": False,
        "enable_wan_speed_test": False,
        "enable_gateway_acl_switches": True,
    },
    "update_intervals": {
        "device_scan_interval": 120,
        "client_scan_interval": 45,
        "app_scan_interval": 600,
        "acl_scan_interval": 90,
    },
    "tracker_settings": {
        "disconnect_timeout": 5,
        "auto_discover_client_trackers": True,
        "auto_discovery_retention_days": 7,
        "auto_discovery_ssids": ["Home"],
        "auto_discovery_include_wired": False,
        "auto_discovery_exclude_guests": False,
        "auto_discovery_exclude_local_macs": False,
        "auto_discovery_require_name": True,
        "auto_discovery_excluded_clients": [],
        "auto_discovery_signal_attributes": False,
    },
}

# Step -> (option key, lowest accepted, highest accepted), from the README.
STEP_RANGES: list[tuple[str, str, int, int]] = [
    ("update_intervals", "device_scan_interval", 30, 3600),
    ("update_intervals", "client_scan_interval", 30, 3600),
    ("update_intervals", "app_scan_interval", 30, 3600),
    ("update_intervals", "acl_scan_interval", 30, 3600),
    ("tracker_settings", "disconnect_timeout", 0, 60),
    ("tracker_settings", "auto_discovery_retention_days", 0, 3650),
]

UNRELATED_OPTION = {"some_other_option": "kept"}


def _entry(hass: HomeAssistant, options: dict[str, Any]) -> MockConfigEntry:
    expires = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_API_URL: "https://test.example.com",
            CONF_OMADA_ID: "test_omada",
            CONF_CLIENT_ID: "cid",
            CONF_CLIENT_SECRET: "csecret",
            CONF_ACCESS_TOKEN: "token",
            CONF_REFRESH_TOKEN: "rtoken",
            CONF_TOKEN_EXPIRES_AT: expires.isoformat(),
            CONF_SELECTED_SITES: ["site_001"],
        },
        options=options,
    )
    entry.add_to_hass(hass)
    return entry


async def _open_step(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> Any:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert step in result["menu_options"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step
    return result


def _form_defaults(result: Any) -> dict[str, Any]:
    defaults: dict[str, Any] = {}
    for marker in result["data_schema"].schema:
        default = marker.default
        defaults[str(marker)] = default() if callable(default) else default
    return defaults


@pytest.mark.parametrize("step", list(STEP_DEFAULTS))
async def test_form_shows_documented_defaults(hass: HomeAssistant, step: str) -> None:
    """Without saved options the form offers the README defaults."""
    entry = _entry(hass, {})

    with patch("custom_components.omada_open_api.async_setup_entry", return_value=True):
        result = await _open_step(hass, entry, step)

    assert _form_defaults(result) == STEP_DEFAULTS[step]


@pytest.mark.parametrize("step", list(STEP_CHANGED))
async def test_form_shows_saved_values(hass: HomeAssistant, step: str) -> None:
    """Saved options replace the defaults in the form."""
    entry = _entry(hass, dict(STEP_CHANGED[step]))

    with patch("custom_components.omada_open_api.async_setup_entry", return_value=True):
        result = await _open_step(hass, entry, step)

    assert _form_defaults(result) == STEP_CHANGED[step]


@pytest.mark.parametrize("step", list(STEP_CHANGED))
async def test_saving_writes_submitted_values_and_keeps_others(
    hass: HomeAssistant, step: str
) -> None:
    """Saving stores exactly the submitted values next to the other options."""
    entry = _entry(hass, dict(UNRELATED_OPTION))

    with patch("custom_components.omada_open_api.async_setup_entry", return_value=True):
        result = await _open_step(hass, entry, step)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], dict(STEP_CHANGED[step])
        )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert dict(entry.options) == {**UNRELATED_OPTION, **STEP_CHANGED[step]}


@pytest.mark.parametrize(("step", "key", "low", "high"), STEP_RANGES)
async def test_range_limits(
    hass: HomeAssistant, step: str, key: str, low: int, high: int
) -> None:
    """The documented limits are accepted; one past each limit is rejected."""
    with patch("custom_components.omada_open_api.async_setup_entry", return_value=True):
        for value, accepted in ((low, True), (high, True), (low - 1, False)):
            entry = _entry(hass, {})
            result = await _open_step(hass, entry, step)
            submitted = {**STEP_DEFAULTS[step], key: value}
            if accepted:
                result = await hass.config_entries.options.async_configure(
                    result["flow_id"], submitted
                )
                assert entry.options[key] == value
            else:
                with pytest.raises(InvalidData):
                    await hass.config_entries.options.async_configure(
                        result["flow_id"], submitted
                    )
        entry = _entry(hass, {})
        result = await _open_step(hass, entry, step)
        with pytest.raises(InvalidData):
            await hass.config_entries.options.async_configure(
                result["flow_id"], {**STEP_DEFAULTS[step], key: high + 1}
            )


@pytest.mark.parametrize(("step", "key", "low", "high"), STEP_RANGES)
async def test_numbers_sent_as_text_are_stored_as_integers(
    hass: HomeAssistant, step: str, key: str, low: int, high: int
) -> None:
    """A number submitted as text is saved as an integer."""
    entry = _entry(hass, {})
    value = (low + high) // 2

    with patch("custom_components.omada_open_api.async_setup_entry", return_value=True):
        result = await _open_step(hass, entry, step)
        await hass.config_entries.options.async_configure(
            result["flow_id"], {**STEP_DEFAULTS[step], key: str(value)}
        )

    assert entry.options[key] == value
    assert isinstance(entry.options[key], int)
