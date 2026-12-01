"""Tests for Omada Open API integration setup and teardown."""

from __future__ import annotations

import logging
import ssl
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from aiohttp.client_reqrep import ConnectionKey
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_VERIFY_SSL
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    ServiceValidationError,
)
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.omada_open_api import (
    _is_certificate_error,
    async_remove_config_entry_device,
    async_setup_entry,
)
from custom_components.omada_open_api.api import OmadaApiAuthError, OmadaApiError
from custom_components.omada_open_api.const import (
    AUTH_MODE_WEB_SESSION,
    CONF_ACCESS_TOKEN,
    CONF_ACL_SCAN_INTERVAL,
    CONF_API_URL,
    CONF_APP_SCAN_INTERVAL,
    CONF_AUTH_MODE,
    CONF_CLIENT_ID,
    CONF_CLIENT_SCAN_INTERVAL,
    CONF_CLIENT_SECRET,
    CONF_CONTROLLER_TYPE,
    CONF_DEVICE_SCAN_INTERVAL,
    CONF_DISCONNECT_TIMEOUT,
    CONF_ENABLE_GATEWAY_ACL_SWITCHES,
    CONF_ENABLE_VPN_SENSORS,
    CONF_ENABLE_WAN_SPEED_TEST,
    CONF_OMADA_ID,
    CONF_PASSWORD,
    CONF_REFRESH_TOKEN,
    CONF_SELECTED_APPLICATIONS,
    CONF_SELECTED_CLIENTS,
    CONF_SELECTED_SITES,
    CONF_TOKEN_EXPIRES_AT,
    CONF_USERNAME,
    CONTROLLER_TYPE_CLOUD,
    CONTROLLER_TYPE_FUSION,
    CONTROLLER_TYPE_LOCAL,
    DOMAIN,
    resolve_verify_ssl,
)
from custom_components.omada_open_api.migrations import (
    migrate_data_to_options,
    migrate_merged_devices,
    migrate_wan_speed_test_button_unique_ids,
)
from custom_components.omada_open_api.registry_cleanup import (
    cleanup_devices,
    cleanup_entities,
    prune_stale_infra_devices,
    purge_absent_band_entities,
)

from .conftest import (
    SAMPLE_CLIENT_WIRELESS,
    SAMPLE_DEVICE_AP,
    SAMPLE_DEVICE_GATEWAY,
    SAMPLE_DEVICE_SWITCH,
    SAMPLE_UPLINK_INFO,
    TEST_API_URL,
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_OMADA_ID,
    TEST_SITE_ID,
    TEST_SITE_NAME,
    _future_token_expiry,
    wire_get_all_clients,
)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_SITE_LIST = [{"siteId": TEST_SITE_ID, "name": TEST_SITE_NAME}]
_DEVICES = [SAMPLE_DEVICE_AP, SAMPLE_DEVICE_SWITCH, SAMPLE_DEVICE_GATEWAY]
_CLIENTS_RESPONSE = {
    "data": [SAMPLE_CLIENT_WIRELESS],
    "totalRows": 1,
    "currentPage": 1,
}


def _build_entry(
    hass: HomeAssistant,
    data_overrides: dict | None = None,
    options: dict | None = None,
):
    """Create and add a MockConfigEntry."""
    data = {
        CONF_API_URL: TEST_API_URL,
        CONF_OMADA_ID: TEST_OMADA_ID,
        CONF_CLIENT_ID: TEST_CLIENT_ID,
        CONF_CLIENT_SECRET: TEST_CLIENT_SECRET,
        CONF_ACCESS_TOKEN: "valid_token",
        CONF_REFRESH_TOKEN: "valid_refresh",
        CONF_TOKEN_EXPIRES_AT: _future_token_expiry(),
        CONF_SELECTED_SITES: [TEST_SITE_ID],
        CONF_SELECTED_CLIENTS: [],
        CONF_SELECTED_APPLICATIONS: [],
    }
    if data_overrides:
        data.update(data_overrides)

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=data,
        options=options or {},
        entry_id="test_entry_id",
    )
    entry.add_to_hass(hass)
    return entry


def _certificate_error() -> OmadaApiError:
    """Wrap an aiohttp certificate failure the way api.py does."""
    key = ConnectionKey("omada.local", 8043, True, True, None, None, None)
    cert_error = aiohttp.ClientConnectorCertificateError(
        key,
        ssl.SSLCertVerificationError(
            1, "certificate verify failed: self-signed certificate"
        ),
    )
    api_error = OmadaApiError(f"Connection error: {cert_error}")
    api_error.__cause__ = cert_error
    return api_error


def _patch_api_client(**overrides):
    """Return a context manager that patches OmadaApiClient construction."""
    mock_instance = MagicMock()
    mock_instance.get_sites = AsyncMock(return_value=_SITE_LIST)
    mock_instance.get_devices = AsyncMock(return_value=_DEVICES)
    mock_instance.get_device_uplink_info = AsyncMock(return_value=SAMPLE_UPLINK_INFO)
    wire_get_all_clients(mock_instance)
    mock_instance.get_clients = AsyncMock(return_value=_CLIENTS_RESPONSE)
    mock_instance.get_client_app_traffic = AsyncMock(return_value=[])
    mock_instance.get_switch_ports_poe = AsyncMock(return_value=[])
    mock_instance.get_poe_usage = AsyncMock(return_value=[])
    mock_instance.get_device_client_stats = AsyncMock(return_value=[])
    mock_instance.check_write_access = AsyncMock(return_value=True)
    mock_instance.get_gateway_info = AsyncMock(return_value={})
    mock_instance.get_site_ssids = AsyncMock(return_value=[])
    mock_instance.get_site_ssids_comprehensive = AsyncMock(return_value=[])
    mock_instance.get_ssid_detail = AsyncMock(return_value={})
    mock_instance.update_ssid_basic_config = AsyncMock()
    mock_instance.get_ap_ssid_overrides = AsyncMock(return_value={"ssidOverrides": []})
    mock_instance.update_ap_ssid_override = AsyncMock()
    mock_instance.get_gateway_wan_status = AsyncMock(return_value=[])
    mock_instance.get_gateway_wan_speed_test_result = AsyncMock(return_value={})
    mock_instance.get_gateway_wan_speed_test_ports = AsyncMock(return_value=[])
    mock_instance.get_gateway_wan_speed_test_history = AsyncMock(return_value=None)
    mock_instance.get_vpn_s2s_stats = AsyncMock(return_value=[])
    mock_instance.get_vpn_server_stats = AsyncMock(return_value=[])
    mock_instance.get_vpn_client_stats = AsyncMock(return_value=[])
    mock_instance.get_device_stats = AsyncMock(return_value=[])
    mock_instance.get_firmware_info = AsyncMock(return_value={})
    mock_instance.get_led_setting = AsyncMock(return_value={"enable": True})
    mock_instance.start_online_upgrade = AsyncMock(return_value={})
    mock_instance.get_ap_radios = AsyncMock(return_value={})
    mock_instance.get_switch_port_details = AsyncMock(return_value=[])
    mock_instance.get_ap_radio_config = AsyncMock(return_value={})
    mock_instance.get_ap_led_setting = AsyncMock(return_value={})
    mock_instance.set_ap_radio_enabled = AsyncMock()
    mock_instance.get_wlan_optimization_status = AsyncMock(
        return_value={"status": 0, "beforeIndex": 55, "afterIndex": 80}
    )
    mock_instance.get_threat_management = AsyncMock(return_value=[])

    for key, value in overrides.items():
        setattr(mock_instance, key, value)

    return patch(
        "custom_components.omada_open_api.OmadaApiClient",
        return_value=mock_instance,
    ), mock_instance


# ---------------------------------------------------------------------------
# TLS verification policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stored", [True, False, None])
def test_resolve_verify_ssl_cloud_always_verifies(stored: bool | None) -> None:
    """Cloud controllers verify TLS regardless of the stored preference."""
    assert resolve_verify_ssl(CONTROLLER_TYPE_CLOUD, stored) is True


@pytest.mark.parametrize(
    ("stored", "expected"),
    [(True, True), (False, False), (None, False)],
)
def test_resolve_verify_ssl_local_honors_stored(
    stored: bool | None, expected: bool
) -> None:
    """Local controllers honor an explicit preference and default to off."""
    assert resolve_verify_ssl(CONTROLLER_TYPE_LOCAL, stored) is expected


def test_resolve_verify_ssl_missing_values_default_off() -> None:
    """Legacy or non-cloud entries with no stored value do not verify."""
    assert resolve_verify_ssl(None, None) is False
    assert resolve_verify_ssl(CONTROLLER_TYPE_FUSION, None) is False


# ---------------------------------------------------------------------------
# Setup tests
# ---------------------------------------------------------------------------


async def test_setup_transport_refusal_defers_to_home_assistant_retry(
    hass: HomeAssistant,
) -> None:
    """Connection refusal during initial sites fetch is not a credential error."""
    entry = _build_entry(hass)
    error = OmadaApiError("Connection error: controller unavailable")
    error.__cause__ = ConnectionRefusedError(111, "Connection refused")
    patcher, mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=error),
    )

    with patcher, pytest.raises(ConfigEntryNotReady, match=r"^controller_unreachable$"):
        await async_setup_entry(hass, entry)

    mock_client.get_sites.assert_awaited_once()


async def test_setup_login_transport_failure_defers_to_retry(
    hass: HomeAssistant,
) -> None:
    """An auth strategy transport failure must not claim bad credentials."""
    entry = _build_entry(hass)
    error = OmadaApiAuthError("Connection error during login")
    error.__cause__ = ConnectionRefusedError(111, "Connection refused")
    patcher, mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=error),
    )

    with patcher, pytest.raises(ConfigEntryNotReady, match=r"^controller_unreachable$"):
        await async_setup_entry(hass, entry)

    mock_client.get_sites.assert_awaited_once()


async def test_setup_login_invalid_credentials_remains_auth_failure(
    hass: HomeAssistant,
) -> None:
    """Real credential rejection remains ConfigEntryAuthFailed."""
    entry = _build_entry(hass)
    patcher, mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=OmadaApiAuthError("wrong password")),
    )

    with patcher, pytest.raises(ConfigEntryAuthFailed):
        await async_setup_entry(hass, entry)

    mock_client.get_sites.assert_awaited_once()


async def test_setup_entry_success(hass: HomeAssistant) -> None:
    """Test successful integration setup with one site."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client()
    shared_session = MagicMock()

    with (
        patcher,
        patch(
            "custom_components.omada_open_api.async_get_clientsession",
            return_value=shared_session,
        ) as mock_get_clientsession,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    mock_get_clientsession.assert_called_once_with(hass, verify_ssl=False)
    assert entry.state is ConfigEntryState.LOADED
    _mock_client.get_sites.assert_awaited_once()
    runtime = entry.runtime_data
    assert runtime.api_client is not None
    assert TEST_SITE_ID in runtime.coordinators
    assert (TEST_SITE_ID, "AA-BB-CC-DD-EE-03") in runtime.wan_speed_test_coordinators
    assert runtime.has_write_access is True


def _fusion_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Create a Fusion (web_session) entry."""
    return _build_entry(
        hass,
        data_overrides={
            CONF_AUTH_MODE: AUTH_MODE_WEB_SESSION,
            CONF_CONTROLLER_TYPE: CONTROLLER_TYPE_FUSION,
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
        },
    )


def _track_sessions() -> tuple[Any, list[aiohttp.ClientSession]]:
    """Record sessions Home Assistant's aiohttp helper creates for the entry."""
    real_session_cls = aiohttp.ClientSession
    sessions: list[aiohttp.ClientSession] = []

    def _create(*args: Any, **kwargs: Any) -> aiohttp.ClientSession:
        session = real_session_cls(*args, **kwargs)
        sessions.append(session)
        return session

    patcher = patch(
        "homeassistant.helpers.aiohttp_client.aiohttp.ClientSession",
        side_effect=_create,
    )
    return patcher, sessions


async def test_fusion_session_closed_on_unload(hass: HomeAssistant) -> None:
    """The Fusion session the entry owns is closed when it unloads."""
    entry = _fusion_entry(hass)
    patcher, _mock_client = _patch_api_client()
    session_patcher, sessions = _track_sessions()

    with patcher, session_patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        assert len(sessions) == 1
        assert not sessions[0].closed
        # Created via async_create_clientsession: HA user agent, unsafe jar.
        assert sessions[0].headers["User-Agent"].startswith("HomeAssistant/")
        assert sessions[0].cookie_jar._unsafe

        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    assert sessions[0].closed


async def test_fusion_session_closed_when_setup_not_ready(
    hass: HomeAssistant,
) -> None:
    """A Fusion setup that fails must not leak its session."""
    entry = _fusion_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=TimeoutError()),
    )
    session_patcher, sessions = _track_sessions()

    with patcher, session_patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert len(sessions) == 1
    assert sessions[0].closed


async def test_setup_entry_success_with_verify_ssl(hass: HomeAssistant) -> None:
    """A stored verify_ssl=True is passed through to the shared session."""
    entry = _build_entry(hass, data_overrides={CONF_VERIFY_SSL: True})
    patcher, _mock_client = _patch_api_client()
    shared_session = MagicMock()

    with (
        patcher,
        patch(
            "custom_components.omada_open_api.async_get_clientsession",
            return_value=shared_session,
        ) as mock_get_clientsession,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    mock_get_clientsession.assert_called_once_with(hass, verify_ssl=True)
    assert entry.state is ConfigEntryState.LOADED


async def test_setup_entry_legacy_cloud_forces_verify_ssl(
    hass: HomeAssistant,
) -> None:
    """A legacy cloud entry lacking verify_ssl still verifies TLS."""
    entry = _build_entry(
        hass,
        data_overrides={CONF_CONTROLLER_TYPE: CONTROLLER_TYPE_CLOUD},
    )
    assert CONF_VERIFY_SSL not in entry.data
    patcher, _mock_client = _patch_api_client()
    shared_session = MagicMock()

    with (
        patcher,
        patch(
            "custom_components.omada_open_api.async_get_clientsession",
            return_value=shared_session,
        ) as mock_get_clientsession,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    mock_get_clientsession.assert_called_once_with(hass, verify_ssl=True)
    assert entry.state is ConfigEntryState.LOADED


def test_is_certificate_error_walks_cause_and_context() -> None:
    """The helper flags direct, caused, contextual, and cyclic chains."""
    direct = ssl.SSLCertVerificationError(1, "certificate verify failed")
    assert _is_certificate_error(direct) is True

    caused = OmadaApiError("Connection error")
    caused.__cause__ = direct
    assert _is_certificate_error(caused) is True

    contextual = OmadaApiError("Connection error")
    contextual.__context__ = _certificate_error()
    assert _is_certificate_error(contextual) is True

    unrelated = OmadaApiError("HTTP 500: server error")
    assert _is_certificate_error(unrelated) is False

    cyclic = OmadaApiError("cycle")
    cyclic.__context__ = cyclic
    assert _is_certificate_error(cyclic) is False


async def test_setup_skips_disabled_vpn_and_wan_speed_test(
    hass: HomeAssistant,
) -> None:
    """Disabled gateway features create no coordinator or API traffic."""
    entry = _build_entry(
        hass,
        options={
            CONF_ENABLE_VPN_SENSORS: False,
            CONF_ENABLE_WAN_SPEED_TEST: False,
        },
    )
    patcher, mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.runtime_data.wan_speed_test_coordinators == {}
    mock_client.get_vpn_s2s_stats.assert_not_awaited()
    mock_client.get_vpn_server_stats.assert_not_awaited()
    mock_client.get_vpn_client_stats.assert_not_awaited()
    mock_client.get_gateway_wan_speed_test_ports.assert_not_awaited()


def test_migrate_wan_speed_test_button_unique_id(hass: HomeAssistant) -> None:
    """The corrected speed-test action keeps the old entity ID."""
    gateway_mac = "AA-BB-CC-DD-EE-03"
    legacy_unique_id = f"{gateway_mac}_1_{gateway_mac}_wan_speed_test"
    corrected_unique_id = f"{gateway_mac}_1_wan_speed_test"
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "button",
        DOMAIN,
        legacy_unique_id,
        suggested_object_id="wan1_run_speed_test",
    )
    legacy_sensor_unique_id = f"{gateway_mac}_1_{gateway_mac}_wan_speed_test_download"
    corrected_sensor_unique_id = f"{gateway_mac}_1_wan_speed_test_download"
    registry.async_get_or_create(
        "sensor",
        DOMAIN,
        legacy_sensor_unique_id,
        suggested_object_id="wan1_speed_test_download",
    )
    coordinator = MagicMock()
    coordinator.data = {
        "ports": [{"port": 1, "portUuid": "1_opaque-port-id", "name": "WAN1"}]
    }

    migrate_wan_speed_test_button_unique_ids(
        hass, {("site-id", gateway_mac): coordinator}
    )

    assert registry.async_get_entity_id("button", DOMAIN, legacy_unique_id) is None
    assert registry.async_get_entity_id("button", DOMAIN, corrected_unique_id) == (
        "button.wan1_run_speed_test"
    )
    assert (
        registry.async_get_entity_id("sensor", DOMAIN, corrected_sensor_unique_id)
        == "sensor.wan1_speed_test_download"
    )


def test_migrate_wan_speed_test_button_removes_duplicate(hass: HomeAssistant) -> None:
    """A prior corrected duplicate yields its entity ID to the legacy entry."""
    gateway_mac = "AA-BB-CC-DD-EE-03"
    legacy_unique_id = f"{gateway_mac}_1_{gateway_mac}_wan_speed_test"
    corrected_unique_id = f"{gateway_mac}_1_wan_speed_test"
    registry = er.async_get(hass)
    legacy = registry.async_get_or_create(
        "button", DOMAIN, legacy_unique_id, suggested_object_id="wan1_run_speed_test"
    )
    duplicate = registry.async_get_or_create(
        "button", DOMAIN, corrected_unique_id, suggested_object_id="wan1_run_speed_test"
    )
    coordinator = MagicMock()
    coordinator.data = {"ports": [{"port": 1, "portUuid": "1_opaque-port-id"}]}

    migrate_wan_speed_test_button_unique_ids(
        hass, {("site-id", gateway_mac): coordinator}
    )

    assert registry.async_get(duplicate.entity_id) is None
    assert registry.async_get_entity_id("button", DOMAIN, corrected_unique_id) == (
        legacy.entity_id
    )


async def test_setup_entry_creates_wan_and_traffic_sensors(
    hass: HomeAssistant,
) -> None:
    """Test setup creates WAN sensors and device traffic sensors."""
    entry = _build_entry(hass)
    wan_port = {
        "portName": "WAN1",
        "mode": 0,
        "status": 1,
        "internetState": 1,
        "ip": "1.2.3.4",
        "rxRate": 100,
        "txRate": 50,
        "rx": 1000,
        "tx": 500,
        "latency": 10,
        "loss": 0,
        "speed": 3,
    }
    patcher, _mock_client = _patch_api_client(
        get_gateway_wan_status=AsyncMock(return_value=[wan_port]),
        get_gateway_wan_speed_test_result=AsyncMock(
            return_value={
                "portSpeedResults": [
                    {
                        "portId": "1_AA-BB-CC-DD-EE-03",
                        "portName": "WAN1",
                        "down": 987_000_000,
                        "up": 123_000_000,
                        "latency": 7,
                    }
                ]
            }
        ),
        get_gateway_wan_speed_test_ports=AsyncMock(
            return_value=[
                {
                    "port": 1,
                    "portUuid": "1_opaque-port-id",
                    "name": "WAN1",
                }
            ]
        ),
    )
    _mock_client.get_vpn_s2s_stats = AsyncMock(return_value=[])
    _mock_client.get_vpn_server_stats = AsyncMock(return_value=[])
    _mock_client.get_vpn_client_stats = AsyncMock(return_value=[])

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    # Verify WAN sensors were created.
    entity_reg = er.async_get(hass)
    wan_entities = [
        e
        for e in entity_reg.entities.values()
        if e.platform == DOMAIN and "wan" in e.unique_id
    ]
    assert len(wan_entities) > 0
    assert any("wan_speed_test_download" in entity.unique_id for entity in wan_entities)
    assert any(
        entity.domain == "button" and "wan_speed_test" in entity.unique_id
        for entity in entity_reg.entities.values()
    )

    # Verify device stats coordinators were created.
    assert len(entry.runtime_data.device_stats_coordinators) > 0


async def test_setup_entry_with_clients(hass: HomeAssistant) -> None:
    """Test setup with selected clients creates client coordinators."""
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA"]},
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert len(entry.runtime_data.client_coordinators) == 1


async def test_setup_entry_with_app_tracking(hass: HomeAssistant) -> None:
    """Test setup with app tracking creates app traffic coordinators."""
    entry = _build_entry(
        hass,
        data_overrides={
            CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA"],
            CONF_SELECTED_APPLICATIONS: ["100", "200"],
        },
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert len(entry.runtime_data.app_traffic_coordinators) == 1


async def test_setup_entry_app_tracking_requires_clients(
    hass: HomeAssistant,
) -> None:
    """Test that app tracking without clients creates no app coordinators."""
    entry = _build_entry(
        hass,
        data_overrides={
            CONF_SELECTED_CLIENTS: [],  # No clients
            CONF_SELECTED_APPLICATIONS: ["100"],
        },
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert len(entry.runtime_data.app_traffic_coordinators) == 0


async def test_setup_entry_auth_failure(hass: HomeAssistant) -> None:
    """Test that authentication failure during setup triggers reauth."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=OmadaApiAuthError("Invalid credentials")),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_entry_skips_missing_site(hass: HomeAssistant) -> None:
    """Test that a selected site not found in API is silently skipped."""
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_SITES: [TEST_SITE_ID, "nonexistent_site"]},
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    # Only the valid site should have a coordinator.
    assert TEST_SITE_ID in entry.runtime_data.coordinators
    assert "nonexistent_site" not in entry.runtime_data.coordinators


@pytest.mark.parametrize(
    ("auth_overrides", "expected_sites"),
    [
        # Fusion: the gateway's only site stands in for a changed site ID.
        (
            {
                CONF_AUTH_MODE: AUTH_MODE_WEB_SESSION,
                CONF_USERNAME: "admin",
                CONF_PASSWORD: "secret",
            },
            ["old_fusion_site"],
        ),
        # Fusion entry from before auth_mode was stored: known by its username.
        ({CONF_USERNAME: "admin", CONF_PASSWORD: "secret"}, ["old_fusion_site"]),
        # OpenAPI: a missing site is skipped, there is no fallback.
        ({}, []),
    ],
)
async def test_setup_entry_single_site_fallback(
    hass: HomeAssistant, auth_overrides: dict, expected_sites: list[str]
) -> None:
    """A missing selected site falls back to the only site on Fusion only.

    Client tracking keeps to sites the controller lists under their selected
    ID, so the fallback site gets no client coordinator.
    """
    entry = _build_entry(
        hass,
        data_overrides={
            CONF_SELECTED_SITES: ["old_fusion_site"],
            **auth_overrides,
        },
        options={CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA"]},
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert list(entry.runtime_data.coordinators) == expected_sites
    assert entry.runtime_data.client_coordinators == []


# ---------------------------------------------------------------------------
# Threat heatmap coordinator setup
# ---------------------------------------------------------------------------


async def test_setup_entry_creates_threat_heatmap_coordinators(
    hass: HomeAssistant,
) -> None:
    """Setup creates one threat heatmap coordinator per window per site."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_threat_management=AsyncMock(return_value=[]),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    coords = entry.runtime_data.threat_heatmap_coordinators
    assert len(coords) == 4
    assert {c.window for c in coords} == {"hourly", "daily", "weekly", "monthly"}
    assert all(c.site_id == TEST_SITE_ID for c in coords)


async def test_setup_entry_tolerates_unsupported_threat_endpoint(
    hass: HomeAssistant,
) -> None:
    """An unsupported threat-management endpoint must not block setup."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_threat_management=AsyncMock(
            side_effect=OmadaApiError("HTTP 404: not found")
        ),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    coords = entry.runtime_data.threat_heatmap_coordinators
    assert len(coords) == 4
    assert all(c.data["available"] is False for c in coords)


# ---------------------------------------------------------------------------
# Unload tests
# ---------------------------------------------------------------------------


async def test_unload_entry(hass: HomeAssistant) -> None:
    """Test that unloading an entry works cleanly."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.NOT_LOADED


# ---------------------------------------------------------------------------
# Reload listener tests
# ---------------------------------------------------------------------------


async def test_reload_skipped_on_token_only_update(hass: HomeAssistant) -> None:
    """Test that updating only auth tokens does not trigger a full reload."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # Simulate a token-only update (as the API client does on refresh).
    # Patch async_reload to verify it is NOT called.
    with (
        patcher,
        patch.object(
            hass.config_entries, "async_reload", new=AsyncMock()
        ) as mock_reload,
    ):
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_ACCESS_TOKEN: "new_token",
                CONF_REFRESH_TOKEN: "new_refresh",
                CONF_TOKEN_EXPIRES_AT: "2026-02-21T00:00:00+00:00",
            },
        )
        await hass.async_block_till_done()

        # Reload should NOT have been called.
        mock_reload.assert_not_called()


# ---------------------------------------------------------------------------
# Write-access probe tests
# ---------------------------------------------------------------------------


async def test_setup_viewer_only_sets_no_write_access(hass: HomeAssistant) -> None:
    """Test that viewer-only credentials set has_write_access to False."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        check_write_access=AsyncMock(return_value=False),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.has_write_access is False


# ---------------------------------------------------------------------------
# Cleanup tests (cleanup_devices / cleanup_entities)
# ---------------------------------------------------------------------------


async def test_cleanup_does_not_remove_infrastructure_devices(
    hass: HomeAssistant,
) -> None:
    """Test that reload does not remove infrastructure devices (APs, switches, etc.)."""
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA"]},
    )
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # Register an infrastructure device (AP) — simulating what platforms do
    dev_reg = dr.async_get(hass)
    ap_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "AA-BB-CC-DD-EE-01")},
        name="Office AP",
    )

    # Simulate adding a new client (options change triggers reload)
    with (
        patcher,
        patch.object(hass.config_entries, "async_reload", new=AsyncMock()),
    ):
        hass.config_entries.async_update_entry(
            entry,
            options={
                **entry.options,
                CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA", "66-77-88-99-00-BB"],
            },
        )
        await hass.async_block_till_done()

    # Infrastructure device should still exist
    assert dev_reg.async_get(ap_device.id) is not None


async def test_cleanup_removes_deselected_client_device(
    hass: HomeAssistant,
) -> None:
    """Test that deselecting a client removes only that client's device."""
    client_mac = "11-22-33-44-55-AA"
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_CLIENTS: [client_mac]},
    )
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # Register a client device and an infrastructure device
    dev_reg = dr.async_get(hass)
    client_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, client_mac)},
        name="Phone",
    )
    ap_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "AA-BB-CC-DD-EE-01")},
        name="Office AP",
    )

    # Deselect the client (remove from selected list)
    with (
        patcher,
        patch.object(hass.config_entries, "async_reload", new=AsyncMock()),
    ):
        hass.config_entries.async_update_entry(
            entry,
            options={**entry.options, CONF_SELECTED_CLIENTS: []},
        )
        await hass.async_block_till_done()

    # Client device should be removed; AP device should remain
    assert dev_reg.async_get(client_device.id) is None
    assert dev_reg.async_get(ap_device.id) is not None


async def test_cleanup_does_not_remove_site_device(
    hass: HomeAssistant,
) -> None:
    """Test that site devices are kept when the site is still selected."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # The site device is created in async_setup_entry
    dev_reg = dr.async_get(hass)
    site_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"site_{TEST_SITE_ID}")},
        name="Test Site",
    )

    # Trigger an options update (no client changes — just add a scan interval)
    with (
        patcher,
        patch.object(hass.config_entries, "async_reload", new=AsyncMock()),
    ):
        hass.config_entries.async_update_entry(
            entry,
            options={**entry.options, CONF_SELECTED_CLIENTS: ["AA-BB-CC-DD-EE-FF"]},
        )
        await hass.async_block_till_done()

    # Site device should still exist
    assert dev_reg.async_get(site_device.id) is not None


async def test_cleanup_no_runtime_data_is_safe(
    hass: HomeAssistant,
) -> None:
    """Test that cleanup functions are safe when runtime_data is missing."""
    entry = _build_entry(hass)
    # Don't set up the entry — no runtime_data exists.
    # These should not raise.
    await cleanup_devices(hass, entry)
    await cleanup_entities(hass, entry)


async def test_cleanup_entities_removes_deselected_app(
    hass: HomeAssistant,
) -> None:
    """Test that deselecting an app removes only that app's traffic entities."""
    entry = _build_entry(
        hass,
        data_overrides={
            CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA"],
            CONF_SELECTED_APPLICATIONS: ["100", "200"],
        },
    )
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # Register fake app traffic entities
    ent_reg = er.async_get(hass)
    kept_entity = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "11-22-33-44-55-AA_100_upload_app_traffic",
        config_entry=entry,
    )
    removed_entity = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "11-22-33-44-55-AA_200_download_app_traffic",
        config_entry=entry,
    )
    unrelated_entity = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "some_other_sensor",
        config_entry=entry,
    )

    # Deselect app 200, keep app 100
    with (
        patcher,
        patch.object(hass.config_entries, "async_reload", new=AsyncMock()),
    ):
        hass.config_entries.async_update_entry(
            entry,
            options={
                **entry.options,
                CONF_SELECTED_APPLICATIONS: ["100"],
            },
        )
        await hass.async_block_till_done()

    # App 100 entity should remain, app 200 entity should be removed
    assert ent_reg.async_get(kept_entity.entity_id) is not None
    assert ent_reg.async_get(removed_entity.entity_id) is None
    assert ent_reg.async_get(unrelated_entity.entity_id) is not None


async def test_cleanup_entities_keeps_all_when_no_apps_deselected(
    hass: HomeAssistant,
) -> None:
    """Test that adding an app does not remove existing app entities."""
    entry = _build_entry(
        hass,
        data_overrides={
            CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA"],
            CONF_SELECTED_APPLICATIONS: ["100"],
        },
    )
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # Register a fake app traffic entity
    ent_reg = er.async_get(hass)
    entity = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "11-22-33-44-55-AA_100_upload_app_traffic",
        config_entry=entry,
    )

    # Add a new app (no deselections)
    with (
        patcher,
        patch.object(hass.config_entries, "async_reload", new=AsyncMock()),
    ):
        hass.config_entries.async_update_entry(
            entry,
            options={
                **entry.options,
                CONF_SELECTED_APPLICATIONS: ["100", "200"],
            },
        )
        await hass.async_block_till_done()

    # Existing entity should remain
    assert ent_reg.async_get(entity.entity_id) is not None


# ---------------------------------------------------------------------------
# Migration tests
# ---------------------------------------------------------------------------


async def test_migrate_data_to_options(hass: HomeAssistant) -> None:
    """Test that legacy keys are moved from data to options."""
    entry = _build_entry(
        hass,
        data_overrides={
            CONF_DEVICE_SCAN_INTERVAL: 120,
            CONF_CLIENT_SCAN_INTERVAL: 45,
        },
    )

    # Before migration, keys are in data
    assert CONF_DEVICE_SCAN_INTERVAL in entry.data
    assert CONF_CLIENT_SCAN_INTERVAL in entry.data

    migrate_data_to_options(hass, entry)

    # After migration, keys moved to options
    assert CONF_DEVICE_SCAN_INTERVAL not in entry.data
    assert CONF_CLIENT_SCAN_INTERVAL not in entry.data
    assert entry.options[CONF_DEVICE_SCAN_INTERVAL] == 120
    assert entry.options[CONF_CLIENT_SCAN_INTERVAL] == 45


async def test_migrate_data_to_options_noop(hass: HomeAssistant) -> None:
    """Test that migration does nothing when no legacy keys exist in data."""
    # Build an entry where options keys are already in options, not data.
    data = {
        CONF_API_URL: TEST_API_URL,
        CONF_OMADA_ID: TEST_OMADA_ID,
        CONF_CLIENT_ID: TEST_CLIENT_ID,
        CONF_CLIENT_SECRET: TEST_CLIENT_SECRET,
        CONF_ACCESS_TOKEN: "valid_token",
        CONF_REFRESH_TOKEN: "valid_refresh",
        CONF_TOKEN_EXPIRES_AT: _future_token_expiry(),
        CONF_SELECTED_SITES: [TEST_SITE_ID],
    }
    options: dict[str, Any] = {
        CONF_SELECTED_CLIENTS: [],
        CONF_SELECTED_APPLICATIONS: [],
    }
    entry = MockConfigEntry(
        domain=DOMAIN, data=data, options=options, entry_id="noop_entry"
    )
    entry.add_to_hass(hass)
    original_data = dict(entry.data)

    migrate_data_to_options(hass, entry)

    # Data should not have changed
    assert dict(entry.data) == original_data


async def test_migrate_data_to_options_clamps_legacy_scan_intervals(
    hass: HomeAssistant,
) -> None:
    """Test that saved scan intervals below 30 seconds are raised safely."""
    entry = _build_entry(
        hass,
        options={
            CONF_DEVICE_SCAN_INTERVAL: 10,
            CONF_CLIENT_SCAN_INTERVAL: 20,
        },
    )

    migrate_data_to_options(hass, entry)

    assert entry.options[CONF_DEVICE_SCAN_INTERVAL] == 30
    assert entry.options[CONF_CLIENT_SCAN_INTERVAL] == 30


async def test_migrate_data_to_options_clamps_legacy_acl_scan_interval(
    hass: HomeAssistant,
) -> None:
    """A saved gateway ACL interval below 30 seconds is raised like the others."""
    entry = _build_entry(hass, options={CONF_ACL_SCAN_INTERVAL: 5})

    migrate_data_to_options(hass, entry)

    assert entry.options[CONF_ACL_SCAN_INTERVAL] == 30


# ---------------------------------------------------------------------------
# Setup error tests
# ---------------------------------------------------------------------------


async def test_setup_entry_timeout_error(hass: HomeAssistant) -> None:
    """Test that TimeoutError raises ConfigEntryNotReady."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=TimeoutError("Connection timed out")),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_entry_os_error(hass: HomeAssistant) -> None:
    """Test that OSError raises ConfigEntryNotReady."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=OSError("Network unreachable")),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_entry_certificate_error_is_retryable(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A wrapped TLS certificate failure raises a retryable ConfigEntryNotReady."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=_certificate_error()),
    )

    with (
        caplog.at_level(logging.WARNING),
        patcher,
        pytest.raises(ConfigEntryNotReady),
    ):
        await async_setup_entry(hass, entry)

    assert "TLS certificate verification failed" in caplog.text


async def test_setup_entry_generic_api_error_propagates(
    hass: HomeAssistant,
) -> None:
    """A non-certificate OmadaApiError is not converted to a retry."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_sites=AsyncMock(side_effect=OmadaApiError("HTTP 500: server error")),
    )

    with patcher, pytest.raises(OmadaApiError):
        await async_setup_entry(hass, entry)


# ---------------------------------------------------------------------------
# Debug service tests
# ---------------------------------------------------------------------------


async def test_debug_ssid_switches_service(hass: HomeAssistant) -> None:
    """Test the debug_ssid_switches service with valid config entry."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # Call the service — should not raise
    await hass.services.async_call(
        DOMAIN,
        "debug_ssid_switches",
        {"config_entry_id": entry.entry_id},
        blocking=True,
    )


async def test_debug_ssid_service_missing_entry(hass: HomeAssistant) -> None:
    """Test debug service with missing config entry raises error."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # Call with non-existent entry ID
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "debug_ssid_switches",
            {"config_entry_id": "nonexistent_entry_id"},
            blocking=True,
        )


async def test_debug_ssid_service_with_ssids(hass: HomeAssistant) -> None:
    """Test debug service logs SSID information."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # Add some fake SSID data to coordinator
    coordinator = entry.runtime_data.coordinators[TEST_SITE_ID]
    coordinator.data["ssids"] = [
        {"id": "ssid_1", "wlanId": "wlan_1", "name": "TestWiFi", "broadcast": True},
    ]

    # Should not raise and should log the SSID info
    await hass.services.async_call(
        DOMAIN,
        "debug_ssid_switches",
        {"config_entry_id": entry.entry_id},
        blocking=True,
    )


# ---------------------------------------------------------------------------
# async_remove_config_entry_device tests
# ---------------------------------------------------------------------------


async def test_remove_device_allows_untracked_device(hass: HomeAssistant) -> None:
    """Test that untracked devices can be removed."""
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA"]},
    )
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # Create an untracked device
    dev_reg = dr.async_get(hass)
    untracked_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "FF-FF-FF-FF-FF-FF")},
        name="Untracked Device",
    )

    # Should allow removal
    result = await async_remove_config_entry_device(hass, entry, untracked_device)
    assert result is True


async def test_remove_device_blocks_selected_client(hass: HomeAssistant) -> None:
    """Test that selected client devices cannot be removed."""
    client_mac = "11-22-33-44-55-AA"
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_CLIENTS: [client_mac]},
    )
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    client_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, client_mac)},
        name="Phone",
    )

    # Should block removal
    result = await async_remove_config_entry_device(hass, entry, client_device)
    assert result is False


async def test_remove_device_blocks_selected_site(hass: HomeAssistant) -> None:
    """Test that selected site devices cannot be removed."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    site_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"site_{TEST_SITE_ID}")},
        name="Test Site",
    )

    # Should block removal (site is still selected)
    result = await async_remove_config_entry_device(hass, entry, site_device)
    assert result is False


async def test_remove_device_allows_deselected_site(hass: HomeAssistant) -> None:
    """Test that devices for deselected sites can be removed."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    # Create a device for a site that is NOT in selected_sites
    other_site_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "site_other_site_id")},
        name="Other Site",
    )

    # Should allow removal (site is not selected)
    result = await async_remove_config_entry_device(hass, entry, other_site_device)
    assert result is True


async def test_remove_device_non_domain_identifiers(hass: HomeAssistant) -> None:
    """Test that devices with non-DOMAIN identifiers are allowed to be removed."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    # Create a device with a different domain identifier
    other_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("other_domain", "some_id")},
        name="Other Domain Device",
    )

    result = await async_remove_config_entry_device(hass, entry, other_device)
    assert result is True


# ---------------------------------------------------------------------------
# Repair issue tests
# ---------------------------------------------------------------------------


async def test_repair_issue_write_access_denied(hass: HomeAssistant) -> None:
    """Test that a repair issue is created when write access is denied."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        check_write_access=AsyncMock(return_value=False),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    issue_reg = ir.async_get(hass)
    issue = issue_reg.async_get_issue(DOMAIN, "write_access_denied")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.translation_key == "write_access_denied"


async def test_repair_issue_write_access_cleared(hass: HomeAssistant) -> None:
    """Test that the write-access issue is cleared when access is granted."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        check_write_access=AsyncMock(return_value=True),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    issue_reg = ir.async_get(hass)
    issue = issue_reg.async_get_issue(DOMAIN, "write_access_denied")
    assert issue is None


async def test_repair_issue_dpi_no_gateway(hass: HomeAssistant) -> None:
    """Test that a repair issue is created when apps selected but no gateway."""
    # Devices without a gateway
    devices_no_gw = [SAMPLE_DEVICE_AP, SAMPLE_DEVICE_SWITCH]
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_APPLICATIONS: ["app_1"]},
    )
    patcher, _mock_client = _patch_api_client(
        get_devices=AsyncMock(return_value=devices_no_gw),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    issue_reg = ir.async_get(hass)
    issue = issue_reg.async_get_issue(DOMAIN, "dpi_no_gateway")
    assert issue is not None
    assert issue.severity == ir.IssueSeverity.WARNING


async def test_repair_issue_dpi_cleared_with_gateway(hass: HomeAssistant) -> None:
    """Test that the DPI issue is cleared when a gateway exists."""
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_APPLICATIONS: ["app_1"]},
    )
    patcher, _mock_client = _patch_api_client()  # includes gateway in default devices

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    issue_reg = ir.async_get(hass)
    issue = issue_reg.async_get_issue(DOMAIN, "dpi_no_gateway")
    assert issue is None


async def test_repair_issue_dpi_cleared_no_apps(hass: HomeAssistant) -> None:
    """Test that the DPI issue is cleared when no apps are selected."""
    entry = _build_entry(hass)  # no selected apps
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    issue_reg = ir.async_get(hass)
    issue = issue_reg.async_get_issue(DOMAIN, "dpi_no_gateway")
    assert issue is None


@pytest.mark.parametrize(
    ("issue_id", "overrides", "options"),
    [
        ("write_access_denied", {}, {}),
        ("dpi_no_gateway", {}, {}),
        ("dpi_no_gateway", {}, {CONF_SELECTED_APPLICATIONS: ["app_1"]}),
    ],
)
async def test_setup_clears_a_previous_repair_issue(
    hass: HomeAssistant, issue_id: str, overrides: dict, options: dict
) -> None:
    """An issue raised by an earlier setup is removed once its cause is gone."""
    ir.async_create_issue(
        hass,
        DOMAIN,
        issue_id,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=issue_id,
    )
    entry = _build_entry(hass, options=options)
    patcher, mock_client = _patch_api_client(**overrides)

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert ir.async_get(hass).async_get_issue(DOMAIN, issue_id) is None
    assert entry.runtime_data.has_write_access is True
    mock_client.check_write_access.assert_awaited_once_with(TEST_SITE_ID)


async def test_write_access_denied_is_stored(hass: HomeAssistant) -> None:
    """A denied write probe is kept in the runtime data and raises an issue."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        check_write_access=AsyncMock(return_value=False),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.runtime_data.has_write_access is False
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "write_access_denied")
    assert issue is not None
    assert issue.is_fixable is False
    assert issue.issue_domain == DOMAIN


async def test_setup_registers_site_device_and_links_client_tracking(
    hass: HomeAssistant,
) -> None:
    """The site device is registered and client/app coordinators use the options."""
    entry = _build_entry(
        hass,
        options={
            CONF_SELECTED_CLIENTS: ["11-22-33-44-55-AA"],
            CONF_SELECTED_APPLICATIONS: ["100"],
            CONF_CLIENT_SCAN_INTERVAL: 120,
            CONF_APP_SCAN_INTERVAL: 900,
            CONF_DISCONNECT_TIMEOUT: 5,
        },
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    site_device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"site_{TEST_SITE_ID}"), entry.entry_id
    )
    assert site_device is not None
    assert site_device.name == f"{TEST_SITE_NAME} - Site"
    assert site_device.manufacturer == "TP-Link"
    assert site_device.model == "Omada Site"
    assert site_device.configuration_url == TEST_API_URL
    assert entry.runtime_data.site_devices[TEST_SITE_ID].id == site_device.id

    (client_coordinator,) = entry.runtime_data.client_coordinators
    assert client_coordinator.site_id == TEST_SITE_ID
    assert client_coordinator.site_name == TEST_SITE_NAME
    assert client_coordinator.site_device_id == site_device.id
    assert client_coordinator.disconnect_timeout == 5
    assert client_coordinator.update_interval.total_seconds() == 120

    (app_coordinator,) = entry.runtime_data.app_traffic_coordinators
    assert app_coordinator.site_id == TEST_SITE_ID
    assert app_coordinator.site_name == TEST_SITE_NAME
    assert app_coordinator.update_interval.total_seconds() == 900


async def test_setup_skips_a_missing_first_site(hass: HomeAssistant) -> None:
    """A missing selected site does not stop the sites after it."""
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_SITES: ["nonexistent_site", TEST_SITE_ID]},
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert list(entry.runtime_data.coordinators) == [TEST_SITE_ID]


@pytest.mark.parametrize(
    ("error", "expected", "key"),
    [
        (OmadaApiAuthError("wrong password"), ConfigEntryAuthFailed, "auth_failed"),
        (TimeoutError(), ConfigEntryNotReady, "cannot_connect"),
        (
            _certificate_error(),
            ConfigEntryNotReady,
            "certificate_verification_failed",
        ),
    ],
)
async def test_setup_errors_use_translation_keys(
    hass: HomeAssistant, error: Exception, expected: type, key: str
) -> None:
    """Setup failures are raised with the integration's translation keys."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(get_sites=AsyncMock(side_effect=error))

    with patcher, pytest.raises(expected) as raised:
        await async_setup_entry(hass, entry)

    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == key


# ---------------------------------------------------------------------------
# Enhanced device removal: active infrastructure blocking
# ---------------------------------------------------------------------------


async def test_remove_device_blocks_active_infrastructure(
    hass: HomeAssistant,
) -> None:
    """Test that active infrastructure devices cannot be removed."""
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    # The AP MAC is in coordinator data — device should be blocked
    ap_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "AA-BB-CC-DD-EE-01")},
        name="Office AP",
    )

    result = await async_remove_config_entry_device(hass, entry, ap_device)
    assert result is False


# ---------------------------------------------------------------------------
# prune_stale_infra_devices tests
# ---------------------------------------------------------------------------


async def test_prune_removes_vanished_infra_device(hass: HomeAssistant) -> None:
    """Test that an infra device whose MAC vanishes from the API is pruned.

    Simulates a device being unadopted/removed from the Omada controller
    (e.g. the user's decommissioned old "Technikkeller" AP): once a
    successful poll no longer reports it, the device and its entities must
    be removed from the registries automatically.
    """
    entry = _build_entry(hass)
    patcher, mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    switch_mac = "AA-BB-CC-DD-EE-02"
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    switch_device = dev_reg.async_get_device_by_identifier(
        (DOMAIN, switch_mac), entry.entry_id
    )
    assert switch_device is not None
    assert er.async_entries_for_device(ent_reg, switch_device.id)

    # Switch is unadopted from the controller — it no longer appears in
    # get_devices() at all (not just marked offline).
    mock_client.get_devices = AsyncMock(
        return_value=[SAMPLE_DEVICE_AP, SAMPLE_DEVICE_GATEWAY]
    )
    coordinator = entry.runtime_data.coordinators[TEST_SITE_ID]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert (
        dev_reg.async_get_device_by_identifier((DOMAIN, switch_mac), entry.entry_id)
        is None
    )
    assert er.async_entries_for_device(ent_reg, switch_device.id) == []


async def test_prune_skips_when_coordinator_unhealthy(hass: HomeAssistant) -> None:
    """Test that a transient poll failure never triggers pruning.

    A failed poll must never look like "device gone" — coordinator.data is
    left untouched by DataUpdateCoordinator on failure, so pruning based on
    it would misinterpret a network blip as a device removal.
    """
    entry = _build_entry(hass)
    patcher, mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    switch_mac = "AA-BB-CC-DD-EE-02"
    dev_reg = dr.async_get(hass)
    assert (
        dev_reg.async_get_device_by_identifier((DOMAIN, switch_mac), entry.entry_id)
        is not None
    )

    mock_client.get_devices = AsyncMock(side_effect=OmadaApiError("Connection lost"))
    coordinator = entry.runtime_data.coordinators[TEST_SITE_ID]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_update_success is False
    assert (
        dev_reg.async_get_device_by_identifier((DOMAIN, switch_mac), entry.entry_id)
        is not None
    )


async def test_prune_does_not_touch_selected_client_or_site_devices(
    hass: HomeAssistant,
) -> None:
    """Test that selected-client and site devices survive a prune pass.

    Client devices live in a separate OmadaClientCoordinator and are never
    present in a site coordinator's data["devices"], so a naive diff would
    misclassify a currently-selected client as "vanished infra". Their
    lifecycle stays owned by cleanup_devices, not this pass.
    """
    client_mac = "11-22-33-44-55-AA"
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_CLIENTS: [client_mac]},
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    client_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, client_mac)},
        name="Phone",
    )
    site_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"site_{TEST_SITE_ID}")},
        name="Test Site",
    )

    coordinator = entry.runtime_data.coordinators[TEST_SITE_ID]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert dev_reg.async_get(client_device.id) is not None
    assert dev_reg.async_get(site_device.id) is not None


async def test_prune_does_not_touch_selected_client_with_colon_format_mac(
    hass: HomeAssistant,
) -> None:
    """Test that a selected client survives a prune pass in real-world MAC format.

    Regression test for GH #25: the config flow stores CONF_SELECTED_CLIENTS
    using the raw colon-separated MAC exactly as returned by the Omada API
    (e.g. "0C:C4:13:1B:30:2F"), and client device identifiers are built from
    that same raw string. Comparing a hyphen-normalized selected-client set
    against a colon-format device identifier always misses, so a freshly
    created client device was immediately pruned as "stale infrastructure"
    on every setup.
    """
    client_mac = "0C:C4:13:1B:30:2F"
    entry = _build_entry(
        hass,
        data_overrides={CONF_SELECTED_CLIENTS: [client_mac]},
    )
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    client_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, client_mac)},
        name="Pixel-6",
    )

    coordinator = entry.runtime_data.coordinators[TEST_SITE_ID]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert dev_reg.async_get(client_device.id) is not None


async def test_prune_no_runtime_data_is_safe(hass: HomeAssistant) -> None:
    """Test that pruning is safe when runtime_data is missing."""
    entry = _build_entry(hass)
    # Don't set up the entry — no runtime_data exists.
    prune_stale_infra_devices(hass, entry)


async def test_prune_ignores_non_domain_identifiers(hass: HomeAssistant) -> None:
    """Test that devices with a non-DOMAIN identifier are left untouched.

    Mirrors the real-world merged-device case: a device can carry
    identifiers from another integration (e.g. "fritz") alongside ours —
    those identifiers must be skipped, not misread as an infra MAC.
    """
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    other_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("other_domain", "some_id")},
        name="Other Domain Device",
    )

    coordinator = entry.runtime_data.coordinators[TEST_SITE_ID]
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert dev_reg.async_get(other_device.id) is not None


# ---------------------------------------------------------------------------
# migrate_merged_devices tests
# ---------------------------------------------------------------------------


async def test_migrate_merged_devices_removes_multi_mac_device(
    hass: HomeAssistant,
) -> None:
    """Test that a device with 2+ non-site DOMAIN identifiers is removed.

    This mirrors the structural signature left by the pre-v1.8.1 IP-
    connections merge bug: a single HA device carrying multiple distinct
    Omada MACs. No legitimate code path creates this today, so it's always
    safe to remove — clean per-MAC devices get recreated on setup.
    """
    entry = _build_entry(hass)
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    mac_a = "AA-BB-CC-DD-EE-01"
    mac_b = "AA-BB-CC-DD-EE-02"
    merged_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, mac_a), (DOMAIN, mac_b)},
        name="Merged Device",
    )
    entity_entry = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{mac_a}_cpu_util",
        config_entry=entry,
        device_id=merged_device.id,
    )

    migrate_merged_devices(hass, entry)

    assert dev_reg.async_get(merged_device.id) is None
    assert ent_reg.async_get(entity_entry.entity_id) is None


async def test_migrate_merged_devices_leaves_single_identifier_devices_alone(
    hass: HomeAssistant,
) -> None:
    """Test that a normal single-MAC device is untouched."""
    entry = _build_entry(hass)
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "AA-BB-CC-DD-EE-01")},
        name="Office AP",
    )

    migrate_merged_devices(hass, entry)

    assert dev_reg.async_get(device.id) is not None


async def test_migrate_merged_devices_ignores_site_identifier(
    hass: HomeAssistant,
) -> None:
    """Test that a site device (single site identifier) is untouched."""
    entry = _build_entry(hass)
    dev_reg = dr.async_get(hass)
    site_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"site_{TEST_SITE_ID}")},
        name="Test Site",
    )

    migrate_merged_devices(hass, entry)

    assert dev_reg.async_get(site_device.id) is not None


async def test_setup_entry_recreates_clean_devices_after_merge(
    hass: HomeAssistant,
) -> None:
    """Test that setup migrates a merged device before platforms load.

    Registering the merged device before calling async_setup simulates the
    real-world case: a device that was already merged by the old bug before
    the user upgraded. After setup, it must be gone and replaced by clean,
    separate per-MAC devices — with no manual UI action required.
    """
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client()

    ap_mac = "AA-BB-CC-DD-EE-01"
    switch_mac = "AA-BB-CC-DD-EE-02"

    dev_reg = dr.async_get(hass)
    dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, ap_mac), (DOMAIN, switch_mac)},
        name="Wohnzimmer",
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # Each MAC now has its own device carrying exactly one identifier — the
    # merge is gone, replaced by clean, separate per-MAC devices.
    ap_device = dev_reg.async_get_device_by_identifier((DOMAIN, ap_mac), entry.entry_id)
    switch_device = dev_reg.async_get_device_by_identifier(
        (DOMAIN, switch_mac), entry.entry_id
    )
    assert ap_device is not None
    assert switch_device is not None
    assert ap_device.identifiers == {(DOMAIN, ap_mac)}
    assert switch_device.identifiers == {(DOMAIN, switch_mac)}


# ---------------------------------------------------------------------------
# async_remove_config_entry_device — merged device fallback
# ---------------------------------------------------------------------------


async def test_remove_device_allows_merged_device(hass: HomeAssistant) -> None:
    """Test that a merged device can be manually removed even though one of
    its MACs is still actively reported by the coordinator.

    This is the defensive fallback for async_remove_config_entry_device:
    the "still active" block that protects normal single-MAC devices must
    never prevent removal of a device carrying multiple merged identifiers.
    """
    entry = _build_entry(hass)
    patcher, _ = _patch_api_client()

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    dev_reg = dr.async_get(hass)
    # AA-BB-CC-DD-EE-01 is the live AP MAC (still in coordinator data);
    # FF-FF-FF-FF-FF-FF is a bogus second identifier simulating the merge.
    merged_device = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, "AA-BB-CC-DD-EE-01"), (DOMAIN, "FF-FF-FF-FF-FF-FF")},
        name="Merged Device",
    )

    result = await async_remove_config_entry_device(hass, entry, merged_device)
    assert result is True


async def test_repair_issue_dpi_not_raised_without_apps(hass: HomeAssistant) -> None:
    """Without selected apps, a site without gateway raises no DPI issue."""
    entry = _build_entry(hass)
    patcher, _mock_client = _patch_api_client(
        get_devices=AsyncMock(return_value=[SAMPLE_DEVICE_AP, SAMPLE_DEVICE_SWITCH]),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert ir.async_get(hass).async_get_issue(DOMAIN, "dpi_no_gateway") is None


async def test_repair_issue_dpi_fields(hass: HomeAssistant) -> None:
    """The DPI issue is a non-fixable warning with its own translation."""
    entry = _build_entry(hass, options={CONF_SELECTED_APPLICATIONS: ["app_1"]})
    patcher, _mock_client = _patch_api_client(
        get_devices=AsyncMock(return_value=[SAMPLE_DEVICE_AP, SAMPLE_DEVICE_SWITCH]),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    issue = ir.async_get(hass).async_get_issue(DOMAIN, "dpi_no_gateway")
    assert issue is not None
    assert issue.is_fixable is False
    assert issue.issue_domain == DOMAIN
    assert issue.translation_key == "dpi_no_gateway"


# ---------------------------------------------------------------------------
# Absent AP band entities
# ---------------------------------------------------------------------------


async def test_purge_absent_band_entities(hass: HomeAssistant) -> None:
    """Band sensors of bands an AP lacks are removed; everything else stays."""
    entry = MockConfigEntry(domain=DOMAIN, entry_id="band_entry")
    entry.add_to_hass(hass)
    reg = er.async_get(hass)
    ap, switch = "AA-BB-CC-DD-EE-01", "AA-BB-CC-DD-EE-02"

    def _add(unique_id: str, platform: str = DOMAIN) -> str:
        return reg.async_get_or_create(
            "sensor", platform, unique_id, config_entry=entry
        ).entity_id

    # Entries that must be skipped come first, so a skip that ended the
    # scan early would leave the later absent bands in place.
    no_separator = _add("clients")
    other_platform = _add(f"{ap}_clients_5g", platform="other")
    non_band = _add(f"{ap}_cpu_util")
    present = _add(f"{ap}_clients_2g")
    absent = _add(f"{ap}_clients_6g")
    switch_band = _add(f"{switch}_clients_2g")
    coordinators = {
        "s0": SimpleNamespace(data=None),
        "s1": SimpleNamespace(
            data={
                "devices": {
                    switch: {"type": "switch", "client_num_2g": 1},
                    ap: {"type": "AP", "client_num_2g": 3},
                }
            }
        ),
    }

    purge_absent_band_entities(
        hass,
        entry,
        coordinators,
        {"clients_2g": "client_num_2g", "clients_6g": "client_num_6g"},
    )

    assert reg.async_get(present) is not None
    assert reg.async_get(absent) is None
    assert reg.async_get(non_band) is not None
    assert reg.async_get(other_platform) is not None
    assert reg.async_get(switch_band) is None
    assert reg.async_get(no_separator) is not None


async def test_fusion_fallback_queries_current_site_keeps_identity(
    hass: HomeAssistant,
) -> None:
    """The fallback polls the gateway's current site but keeps entity IDs (#196).

    The Omada API addresses a site by its current ID, so requests must use it.
    Unique IDs and the site device keep the selected ID, so a changed Fusion
    site ID does not orphan the existing entities.
    """
    entry = _build_entry(
        hass,
        data_overrides={
            CONF_SELECTED_SITES: ["old_fusion_site"],
            CONF_AUTH_MODE: AUTH_MODE_WEB_SESSION,
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
        },
    )
    patcher, mock_client = _patch_api_client(
        get_threat_management=AsyncMock(return_value=[]),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    coordinator = entry.runtime_data.coordinators["old_fusion_site"]
    assert coordinator.site_id == TEST_SITE_ID
    mock_client.get_devices.assert_awaited_with(TEST_SITE_ID)
    assert {c.site_id for c in entry.runtime_data.threat_heatmap_coordinators} == {
        TEST_SITE_ID
    }

    device_identifiers = {
        ident
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
        for ident in device.identifiers
    }
    assert (DOMAIN, "site_old_fusion_site") in device_identifiers
    assert (DOMAIN, f"site_{TEST_SITE_ID}") not in device_identifiers
    entity_reg = er.async_get(hass)
    unique_ids = {
        e.unique_id
        for e in er.async_entries_for_config_entry(entity_reg, entry.entry_id)
    }
    assert f"{DOMAIN}_old_fusion_site_led" in unique_ids
    assert "site_old_fusion_site_threat_heatmap_daily" in unique_ids
    assert not any(TEST_SITE_ID in uid for uid in unique_ids if "site" in uid)


async def test_fusion_fallback_acl_requests_current_site_keeps_identity(
    hass: HomeAssistant,
) -> None:
    """Gateway ACLs are read from the current site but keep the selected ID (#196).

    Same contract as the other site-bound entities: requests use the site the
    controller lists now, while unique IDs and the site device keep the ID
    stored in the config entry.
    """
    entry = _build_entry(
        hass,
        data_overrides={
            CONF_SELECTED_SITES: ["old_fusion_site"],
            CONF_AUTH_MODE: AUTH_MODE_WEB_SESSION,
            CONF_USERNAME: "admin",
            CONF_PASSWORD: "secret",
        },
        options={CONF_ENABLE_GATEWAY_ACL_SWITCHES: True},
    )
    patcher, mock_client = _patch_api_client(
        get_gateway_acls=AsyncMock(
            return_value=[{"id": "acl-1", "description": "Block IoT", "status": True}]
        ),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    acl_coordinator = entry.runtime_data.acl_coordinators["old_fusion_site"]
    assert acl_coordinator.site_id == TEST_SITE_ID
    assert acl_coordinator.entry_site_id == "old_fusion_site"
    # The site name appears in the error message of a failed ACL refresh.
    assert (
        acl_coordinator.site_name
        == entry.runtime_data.coordinators["old_fusion_site"].site_name
    )
    mock_client.get_gateway_acls.assert_awaited_with(TEST_SITE_ID)
    entity_reg = er.async_get(hass)
    assert (
        entity_reg.async_get_entity_id(
            "switch", DOMAIN, f"{DOMAIN}_old_fusion_site_acl_acl-1"
        )
        is not None
    )
    assert (
        entity_reg.async_get_entity_id(
            "switch", DOMAIN, f"{DOMAIN}_{TEST_SITE_ID}_acl_acl-1"
        )
        is None
    )


async def test_acl_coordinators_not_created_without_write_access(
    hass: HomeAssistant,
) -> None:
    """The opt-in alone is not enough: read-only credentials poll no ACLs."""
    entry = _build_entry(hass, options={CONF_ENABLE_GATEWAY_ACL_SWITCHES: True})
    patcher, mock_client = _patch_api_client(
        check_write_access=AsyncMock(return_value=False),
        get_gateway_acls=AsyncMock(return_value=[]),
    )

    with patcher:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.acl_coordinators == {}
    mock_client.get_gateway_acls.assert_not_awaited()
