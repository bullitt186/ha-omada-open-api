"""Services of the Omada Open API integration."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
import probatio as vol

from .api import OmadaApiError
from .clients import normalize_client_mac
from .const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant, ServiceCall

    from .types import OmadaConfigEntry, OmadaRuntimeData

_LOGGER = logging.getLogger(__name__)


def _mac(value: object) -> str:
    """Validate a client MAC (any separator style) and return it normalized."""
    mac = normalize_client_mac(cv.string(value))
    if not re.fullmatch(r"[0-9A-F]{12}", mac):
        raise vol.Invalid(f"{value!r} is not a MAC address")
    return mac


_RENAME_SCHEMA = vol.Schema(
    {
        vol.Optional("config_entry_id"): cv.string,
        vol.Required("mac"): _mac,
        vol.Required("name"): vol.All(cv.string, vol.Length(min=1)),
    }
)


def _resolve_entry(
    hass: HomeAssistant, config_entry_id: str | None
) -> OmadaConfigEntry:
    """Return the loaded Omada entry a service call targets."""
    if not config_entry_id:
        # Documented fallback: use the first loaded Omada entry.
        loaded = hass.config_entries.async_loaded_entries(DOMAIN)
        if not loaded:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="no_loaded_entry",
            )
        return loaded[0]
    target_entry = hass.config_entries.async_get_entry(config_entry_id)
    if not target_entry or target_entry.domain != DOMAIN:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_found",
            translation_placeholders={"config_entry_id": config_entry_id},
        )
    if target_entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_loaded",
            translation_placeholders={"config_entry_id": config_entry_id},
        )
    return target_entry


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the integration's services (action-setup rule)."""

    async def debug_ssid_switches_service(call: ServiceCall) -> None:
        """Service to dump SSID switch diagnostic information."""
        target_entry = _resolve_entry(hass, call.data.get("config_entry_id"))
        config_entry_id = target_entry.entry_id
        runtime_data: OmadaRuntimeData = target_entry.runtime_data
        coordinators = runtime_data.coordinators
        has_write_access = runtime_data.has_write_access
        site_devices = runtime_data.site_devices
        _LOGGER.info("=== SSID Switch Diagnostic Info ===")
        _LOGGER.info("Config Entry: %s (%s)", target_entry.title, config_entry_id)
        _LOGGER.info("Write Access: %s", has_write_access)
        _LOGGER.info("Coordinators: %d", len(coordinators))
        _LOGGER.info("Site Devices: %d", len(site_devices))
        total_ssids = 0
        for site_id, coordinator in coordinators.items():
            ssids = coordinator.data.get("ssids", [])
            total_ssids += len(ssids)
            _LOGGER.info(
                "  Site '%s': %d SSIDs",
                site_id,
                len(ssids),
            )
            for ssid in ssids:
                _LOGGER.info(
                    "    - ID: %s, wlanId: %s, name: %s, broadcast: %s",
                    ssid.get("id", "missing"),
                    ssid.get("wlanId", "missing"),
                    ssid.get("name", "missing"),
                    ssid.get("broadcast", "missing"),
                )
        _LOGGER.info("Total SSIDs across all sites: %d", total_ssids)
        entity_reg = er.async_get(hass)
        ssid_switches = [
            ent
            for ent in entity_reg.entities.values()
            if ent.config_entry_id == config_entry_id
            and ent.domain == "switch"
            and "ssid" in ent.unique_id
        ]
        _LOGGER.info("SSID switch entities created: %d", len(ssid_switches))
        for ent in ssid_switches:
            _LOGGER.info("  - %s (%s)", ent.entity_id, ent.unique_id)
        _LOGGER.info("=== End SSID Switch Diagnostic Info ===")

    async def rename_client_service(call: ServiceCall) -> None:
        """Rename a client on the controller (Home Assistant names are untouched)."""
        entry = _resolve_entry(hass, call.data.get("config_entry_id"))
        mac = call.data["mac"]
        coordinators = entry.runtime_data.coordinators
        # The client's site and its spelling of the MAC come from the clients the
        # controller lists as connected; an offline client is only found when the
        # entry has a single site, with the MAC in Omada format.
        site_id: str | None = None
        client_mac = "-".join(mac[i : i + 2] for i in range(0, 12, 2))
        for coord_site_id, coordinator in coordinators.items():
            for client in (coordinator.data or {}).get("all_clients", []):
                if normalize_client_mac(client.get("mac") or "") == mac:
                    site_id, client_mac = coord_site_id, client["mac"]
        if site_id is None and len(coordinators) == 1:
            site_id = next(iter(coordinators))
        if site_id is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="client_site_unknown",
                translation_placeholders={"mac": client_mac},
            )
        try:
            await entry.runtime_data.api_client.rename_client(
                site_id, client_mac, call.data["name"]
            )
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="client_rename_failed",
                translation_placeholders={"mac": client_mac},
            ) from err

    hass.services.async_register(
        DOMAIN,
        "debug_ssid_switches",
        debug_ssid_switches_service,
    )
    hass.services.async_register(
        DOMAIN, "rename_client", rename_client_service, schema=_RENAME_SCHEMA
    )
