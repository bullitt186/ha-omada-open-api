"""Switch platform for Omada Open API integration."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.components.switch.const import SwitchDeviceClass
from homeassistant.const import STATE_OFF, EntityCategory
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.restore_state import RestoreEntity

from .api import OmadaApiError
from .clients import normalize_client_mac
from .const import (
    CONF_ENABLE_CLIENT_BLOCK_SWITCH,
    DOMAIN,
    POE_PORT_PATCH_FALLBACK_ERRORS,
)
from .coordinator import (
    OmadaAclCoordinator,
    OmadaClientCoordinator,
    OmadaSiteCoordinator,
)
from .entity import OmadaEntity

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .types import OmadaConfigEntry

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 1


def _new_ap_led_entities(
    coord: OmadaSiteCoordinator,
    devices: dict[str, dict[str, Any]],
    known_ap_led_keys: set[str],
) -> list[SwitchEntity]:
    """Return new AP LED switch entities for APs not yet tracked."""
    new_entities: list[SwitchEntity] = []
    for ap_mac, ap_device in devices.items():
        if ap_device.get("type", "").lower() != "ap":
            continue
        led_key = f"{ap_mac}_led"
        if led_key in known_ap_led_keys:
            continue
        known_ap_led_keys.add(led_key)
        new_entities.append(
            OmadaApLedSwitch(
                coordinator=coord,
                ap_mac=ap_mac,
                ap_name=ap_device.get("name", ap_mac),
            )
        )
    return new_entities


def _async_setup_acl_switches(
    entry: OmadaConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add gateway ACL switches and track rules that appear later."""
    known_acl_ids: set[tuple[str, str]] = set()
    for acl_site_id, acl_coord in entry.runtime_data.acl_coordinators.items():

        @callback
        def _async_check_new_acls(
            coord: OmadaAclCoordinator = acl_coord,
            sid: str = acl_site_id,
        ) -> None:
            """Add switches for newly discovered gateway ACL rules."""
            # data is None until a first successful refresh; the listener
            # fires again once the ACL endpoint starts answering.
            rules = coord.data or {}
            new_ids = {(sid, acl_id) for acl_id in rules} - known_acl_ids
            if not new_ids:
                return
            known_acl_ids.update(new_ids)
            async_add_entities(
                [OmadaAclSwitch(coord, acl_id) for _, acl_id in sorted(new_ids)]
            )

        _async_check_new_acls()
        entry.async_on_unload(acl_coord.async_add_listener(_async_check_new_acls))


async def async_setup_entry(  # pylint: disable=too-many-branches,too-many-statements
    hass: HomeAssistant,
    entry: OmadaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Omada switch entities from a config entry."""
    rd = entry.runtime_data
    has_write_access: bool = rd.has_write_access
    coordinators: dict[str, OmadaSiteCoordinator] = rd.coordinators

    # --- Static entities (one per site, don't change dynamically) ---
    # The write probe is based on site LED settings, which may be denied
    # for least-privilege users even when device-level controls are allowed.
    # Keep LED switch gated, but do not use this gate for PoE/SSID controls.
    if has_write_access:
        static_entities: list[SwitchEntity] = [
            OmadaLedSwitch(coordinator) for coordinator in coordinators.values()
        ]
        if static_entities:
            async_add_entities(static_entities)
    else:
        _LOGGER.info(
            "Skipping LED switches — site LED write probe denied; "
            "continuing with device-level controls"
        )

    # --- Dynamic PoE + SSID + AP SSID switches (per-device/per-config) ---
    known_poe_ports: set[str] = set()
    known_ssid_keys: set[str] = set()
    known_ap_ssid_keys: set[str] = set()
    known_ap_led_keys: set[str] = set()

    for site_id, site_coord in coordinators.items():

        @callback
        def _async_check_new_device_switches(  # pylint: disable=too-many-locals
            coord: OmadaSiteCoordinator = site_coord,
            sid: str = site_id,
        ) -> None:
            """Add switches for newly discovered PoE ports and AP SSID overrides."""
            new_entities: list[SwitchEntity] = []

            # PoE switches for new ports.
            poe_ports = coord.data.get("poe_ports", {})
            new_poe = set(poe_ports.keys()) - known_poe_ports
            if new_poe:
                known_poe_ports.update(new_poe)
                new_entities.extend(
                    OmadaPoeSwitch(coordinator=coord, port_key=pk) for pk in new_poe
                )

            # Site-wide SSID switches for new SSIDs.
            ssids = coord.data.get("ssids", [])
            site_device_identifier = f"site_{sid}"
            for ssid in ssids:
                ssid_id = ssid.get("ssidId")
                wlan_id = ssid.get("wlanId")
                if not ssid_id or not wlan_id:
                    continue
                key = f"{sid}_{ssid_id}"
                if key not in known_ssid_keys:
                    if sid not in rd.site_devices:
                        continue
                    known_ssid_keys.add(key)
                    new_entities.append(
                        OmadaSsidSwitch(
                            coordinator=coord,
                            site_device_id=site_device_identifier,
                            ssid_data=ssid,
                        )
                    )

            # Per-AP SSID switches for new AP+SSID combos.
            ap_overrides = coord.data.get("ap_ssid_overrides", {})
            devices = coord.data.get("devices", {})
            for ap_mac, override_data in ap_overrides.items():
                ap_device = devices.get(ap_mac, {})
                ap_name = ap_device.get("name", ap_mac)
                for ssid_override in override_data.get("ssidOverrides", []):
                    entry_id = ssid_override.get("ssidEntryId")
                    if entry_id is not None:
                        ap_key = f"{ap_mac}_{entry_id}"
                        if ap_key not in known_ap_ssid_keys:
                            known_ap_ssid_keys.add(ap_key)
                            new_entities.append(
                                OmadaApSsidSwitch(
                                    coordinator=coord,
                                    ap_mac=ap_mac,
                                    ap_name=ap_name,
                                    ssid_data=ssid_override,
                                )
                            )

            # Per-AP LED switches.
            new_entities.extend(_new_ap_led_entities(coord, devices, known_ap_led_keys))

            # Per-AP radio band switches.
            ap_radio_config = coord.data.get("ap_radio_config", {})
            for ap_mac, radio_config in ap_radio_config.items():
                for band, setting_key in _BAND_TO_SETTING_KEY.items():
                    if setting_key in radio_config:
                        radio_key = f"{ap_mac}_radio_{band}"
                        if radio_key not in known_ap_ssid_keys:
                            known_ap_ssid_keys.add(radio_key)
                            new_entities.append(
                                OmadaApRadioSwitch(
                                    coordinator=coord,
                                    ap_mac=ap_mac,
                                    band=band,
                                    radio_setting_key=setting_key,
                                )
                            )

            if new_entities:
                async_add_entities(new_entities)

        _async_check_new_device_switches()
        entry.async_on_unload(
            site_coord.async_add_listener(_async_check_new_device_switches)
        )

    # --- Dynamic gateway ACL switches (opt-in, write access only) ---
    _async_setup_acl_switches(entry, async_add_entities)

    # --- Dynamic client block/unblock switches (optional) ---
    if not entry.options.get(CONF_ENABLE_CLIENT_BLOCK_SWITCH, True):
        return
    known_client_macs: set[str] = set()
    client_coordinators: list[OmadaClientCoordinator] = rd.client_coordinators

    for client_coord in client_coordinators:

        @callback
        def _async_check_new_clients(
            coord: OmadaClientCoordinator = client_coord,
        ) -> None:
            """Add block/unblock switches for newly discovered clients."""
            new_macs = set(coord.data.keys()) - known_client_macs
            if not new_macs:
                return

            known_client_macs.update(new_macs)

            new_entities: list[SwitchEntity] = [
                OmadaClientBlockSwitch(coord, mac) for mac in new_macs
            ]
            if new_entities:
                async_add_entities(new_entities)

        _async_check_new_clients()
        entry.async_on_unload(client_coord.async_add_listener(_async_check_new_clients))


class OmadaPoeSwitch(
    OmadaEntity[OmadaSiteCoordinator],
    SwitchEntity,
):
    """Switch entity to control PoE on a switch port."""

    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: OmadaSiteCoordinator,
        port_key: str,
    ) -> None:
        """Initialize the PoE switch entity.

        Args:
            coordinator: Site coordinator that provides PoE data
            port_key: Key in poe_ports dict (format: switchMac_portNum)

        """
        super().__init__(coordinator)
        self._port_key = port_key

        port_data = coordinator.data.get("poe_ports", {}).get(port_key, {})
        switch_mac: str = port_data.get("switch_mac", "")
        port_num: int = port_data.get("port", 0)
        port_name: str = port_data.get("port_name", f"Port {port_num}")

        self._switch_mac = switch_mac
        self._port_num = port_num

        self._attr_unique_id = f"{switch_mac}_port{port_num}_poe"
        self._attr_translation_key = "poe"
        self._attr_translation_placeholders = {"port_name": port_name}

        # Link to the parent switch device.
        self._attr_device_info = {
            "identifiers": {(DOMAIN, switch_mac)},
        }

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    @property
    def is_on(self) -> bool | None:
        """Return True if PoE is enabled on this port."""
        port_data = self.coordinator.data.get("poe_ports", {}).get(self._port_key)
        if port_data is None:
            return None
        return bool(port_data.get("poe_enabled", False))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return extra state attributes."""
        port_data = self.coordinator.data.get("poe_ports", {}).get(self._port_key)
        if port_data is None:
            return {}
        return {
            "port": port_data.get("port"),
            "port_name": port_data.get("port_name"),
            "power": port_data.get("power"),
            "voltage": port_data.get("voltage"),
            "current": port_data.get("current"),
        }

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        if not self.coordinator.last_update_success:
            return False
        return (
            self.coordinator.data.get("poe_ports", {}).get(self._port_key) is not None
        )

    # ------------------------------------------------------------------
    # Control
    # ------------------------------------------------------------------

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable PoE on this port."""
        await self._set_poe(enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable PoE on this port."""
        await self._set_poe(enabled=False)

    async def _set_poe(self, *, enabled: bool) -> None:
        """Set PoE mode after enabling profile override.

        Args:
            enabled: Whether to enable or disable PoE

        """
        site_id: str = self.coordinator.data.get("site_id", "")
        api = self.coordinator.api_client

        try:
            try:
                # Profile override must be enabled before changing PoE mode.
                await api.set_port_profile_override(
                    site_id, self._switch_mac, self._port_num, enable=True
                )
                await api.set_port_poe_mode(
                    site_id, self._switch_mac, self._port_num, poe_enabled=enabled
                )
            except OmadaApiError as err:
                # Some controller and switch combinations reject these
                # endpoints outright; patching the port object works there.
                if err.error_code not in POE_PORT_PATCH_FALLBACK_ERRORS:
                    raise
                _LOGGER.debug(
                    "PoE endpoints rejected %s port %d (%s), patching the port",
                    self._switch_mac,
                    self._port_num,
                    err,
                )
                await api.set_port_poe_via_port_patch(
                    site_id, self._switch_mac, self._port_num, poe_enabled=enabled
                )
        except OmadaApiError as err:
            _LOGGER.debug(
                "PoE control failed for %s port %d: %s",
                self._switch_mac,
                self._port_num,
                err,
            )
            if err.error_code in (-1005, -1007):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="poe_permission_denied",
                    translation_placeholders={
                        "mac": self._switch_mac,
                        "port": str(self._port_num),
                    },
                ) from err
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="poe_failed",
                translation_placeholders={
                    "mac": self._switch_mac,
                    "port": str(self._port_num),
                    "error": str(err),
                },
            ) from err

        # Refresh coordinator data to reflect the change.
        await self.coordinator.async_request_refresh()


class OmadaClientBlockSwitch(
    OmadaEntity[OmadaClientCoordinator],
    SwitchEntity,
    RestoreEntity,
):
    """Switch entity to block/unblock a client.

    When the switch is ON the client is allowed (not blocked).
    When the switch is OFF the client is blocked.

    Controllers that only offer the v1 clients endpoint (no v2, e.g. 5.15)
    list online clients only, so a blocked client disappears from the
    coordinator data. The switch remembers a block it made or last saw on the
    controller (and restores it after a restart) and stays available and off
    while the client is hidden, so it can still be unblocked. A client that is
    missing without a known block is offline and the switch is unavailable.
    """

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        coordinator: OmadaClientCoordinator,
        client_mac: str,
    ) -> None:
        """Initialize the client block switch."""
        super().__init__(coordinator)
        self._client_mac = client_mac

        client_data = coordinator.data.get(client_mac, {})
        client_name = (
            client_data.get("name") or client_data.get("host_name") or client_mac
        )

        self._known_blocked = bool(client_data.get("blocked", False))
        self._attr_translation_key = "network_access"
        self._attr_unique_id = f"{DOMAIN}_{client_mac}_block"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, client_mac)},
            name=client_name,
        )

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    async def async_added_to_hass(self) -> None:
        """Restore a block the controller no longer reports after a restart."""
        await super().async_added_to_hass()
        if self.coordinator.data.get(self._client_mac) is not None:
            return
        if (last_state := await self.async_get_last_state()) is not None:
            self._known_blocked = last_state.state == STATE_OFF

    @callback
    def _handle_coordinator_update(self) -> None:
        """Track the block state from the controller.

        A listed client carries its own block state. For a client the
        controller no longer lists, the site's blocked list decides when it was
        read, so an unblock made outside Home Assistant (e.g. in the Omada app)
        shows up; otherwise the remembered block stands.
        """
        client = self.coordinator.data.get(self._client_mac)
        if client is not None:
            self._known_blocked = bool(client.get("blocked", False))
        elif (blocked := self.coordinator.blocked_macs) is not None:
            self._known_blocked = normalize_client_mac(self._client_mac) in blocked
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool | None:
        """Return True if client is NOT blocked (has network access)."""
        client = self.coordinator.data.get(self._client_mac)
        if client is None:
            return False if self._known_blocked else None
        # Inverted: is_on = not blocked.
        return not client.get("blocked", False)

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        if not self.coordinator.last_update_success:
            return False
        if self.coordinator.data.get(self._client_mac) is not None:
            return True
        # A blocked client is hidden by controllers that only list online
        # clients; keep the switch usable so it can be unblocked.
        return self._known_blocked

    # ------------------------------------------------------------------
    # Control
    # ------------------------------------------------------------------

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Unblock the client (allow network access)."""
        try:
            await self.coordinator.api_client.unblock_client(
                self.coordinator.site_id, self._client_mac
            )
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="client_unblock_failed",
                translation_placeholders={"mac": self._client_mac},
            ) from err
        self._known_blocked = False
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Block the client (deny network access)."""
        try:
            await self.coordinator.api_client.block_client(
                self.coordinator.site_id, self._client_mac
            )
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="client_block_failed",
                translation_placeholders={"mac": self._client_mac},
            ) from err
        self._known_blocked = True
        await self.coordinator.async_request_refresh()


class OmadaAclSwitch(
    OmadaEntity[OmadaAclCoordinator],
    SwitchEntity,
):
    """Switch entity to enable or disable one gateway ACL rule.

    The state is read from the coordinator, so it follows changes made in
    the controller UI.
    """

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: OmadaAclCoordinator, acl_id: str) -> None:
        """Initialize the gateway ACL switch."""
        super().__init__(coordinator)
        self._acl_id = acl_id
        self._acl_name: str = self._display_name(coordinator.data.get(acl_id, {}))
        self._attr_translation_key = "gateway_acl"
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_site_id}_acl_{acl_id}"
        self._attr_translation_placeholders = {"acl_name": self._acl_name}
        # Attach to the site device so the switch shows on its page.
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"site_{coordinator.entry_site_id}")},
        )

    def _display_name(self, rule: dict[str, Any]) -> str:
        """Return the entity name: zero-padded index plus rule description.

        The index prefix makes the alphabetical entity order equal to the rule
        order in the controller, where order decides which rule matches first.
        """
        # Profile and custom rules identify themselves by their description.
        description: str = rule.get("description") or rule.get("name") or self._acl_id
        index = rule.get("index")
        if isinstance(index, int):
            return f"{index:02d} {description}"
        return description

    @callback
    def _handle_coordinator_update(self) -> None:
        """Refresh the name, since rules can be reordered in the controller."""
        rule = self.coordinator.data.get(self._acl_id)
        if rule is not None:
            self._acl_name = self._display_name(rule)
            self._attr_translation_placeholders = {"acl_name": self._acl_name}
            # Home Assistant caches the translated name and only drops that
            # cache when _attr_name changes, so drop it here the same way its
            # own _attr_ setters do. Otherwise a reordered rule keeps its old
            # index in the name.
            self.__dict__.pop("name", None)
        super()._handle_coordinator_update()

    @property
    def is_on(self) -> bool | None:
        """Return True if the rule is enabled."""
        rule = self.coordinator.data.get(self._acl_id)
        if rule is None:
            return None
        return bool(rule.get("status"))

    @property
    def available(self) -> bool:
        """Return if the entity is available (rule still exists)."""
        return (
            bool(self.coordinator.last_update_success)
            and self._acl_id in self.coordinator.data
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the ACL rule."""
        await self._set_status(enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the ACL rule."""
        await self._set_status(enabled=False)

    async def _set_status(self, *, enabled: bool) -> None:
        """Write the rule status and refresh the coordinator."""
        try:
            await self.coordinator.api_client.set_gateway_acl_status(
                self.coordinator.site_id, self._acl_id, enabled=enabled
            )
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="gateway_acl_failed",
                translation_placeholders={
                    "acl_name": self._acl_name,
                    "error": str(err),
                },
            ) from err
        await self.coordinator.async_request_refresh()


class OmadaLedSwitch(
    OmadaEntity[OmadaSiteCoordinator],
    SwitchEntity,
):
    """Switch entity to control site-wide LED setting."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: OmadaSiteCoordinator,
    ) -> None:
        """Initialize the LED switch."""
        super().__init__(coordinator)
        self._attr_translation_key = "led"
        self._attr_unique_id = f"{DOMAIN}_{coordinator.entry_site_id}_led"
        # Attach to the site device so the switch shows on its page (GH #127).
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"site_{coordinator.entry_site_id}")},
        )

    @property
    def is_on(self) -> bool | None:
        """Return True if LED is enabled."""
        enabled: bool | None = self.coordinator.data.get("site_led_enabled")
        return enabled

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return bool(self.coordinator.last_update_success)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable LEDs."""
        await self._set_led(enable=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable LEDs."""
        await self._set_led(enable=False)

    async def _set_led(self, *, enable: bool) -> None:
        """Write the site LED setting and reflect it in coordinator data."""
        try:
            await self.coordinator.api_client.set_led_setting(
                self.coordinator.site_id, enable=enable
            )
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="site_led_failed",
                translation_placeholders={"site": self.coordinator.site_name},
            ) from err
        self.coordinator.data["site_led_enabled"] = enable
        self.async_write_ha_state()


class OmadaApLedSwitch(
    OmadaEntity[OmadaSiteCoordinator],
    SwitchEntity,
):
    """Switch entity to control an individual AP LED setting."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: OmadaSiteCoordinator,
        ap_mac: str,
        ap_name: str,
    ) -> None:
        """Initialize the AP LED switch."""
        super().__init__(coordinator)
        self._ap_mac = ap_mac
        self._attr_translation_key = "ap_led"
        self._attr_translation_placeholders = {"ap_name": ap_name}
        self._attr_unique_id = f"{ap_mac}_led"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, ap_mac)},
        }

    @property
    def is_on(self) -> bool | None:
        """Return True if LED is explicitly enabled for this AP."""
        ap_data = self.coordinator.data.get("devices", {}).get(self._ap_mac)
        if ap_data is None:
            return None

        led_setting = ap_data.get("led_setting")
        if led_setting is None:
            return None
        return bool(led_setting == 1)

    @property
    def available(self) -> bool:
        """Return whether this entity is available."""
        if not self.coordinator.last_update_success:
            return False
        return self._ap_mac in self.coordinator.data.get("devices", {})

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the AP LED."""
        try:
            await self.coordinator.api_client.set_ap_led_setting(
                self.coordinator.site_id,
                self._ap_mac,
                led_setting=1,
            )
            ap_data = self.coordinator.data.get("devices", {}).get(self._ap_mac)
            if ap_data is not None:
                ap_data["led_setting"] = 1
            self.async_write_ha_state()
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ap_led_enable_failed",
                translation_placeholders={"mac": self._ap_mac},
            ) from err

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the AP LED."""
        try:
            await self.coordinator.api_client.set_ap_led_setting(
                self.coordinator.site_id,
                self._ap_mac,
                led_setting=0,
            )
            ap_data = self.coordinator.data.get("devices", {}).get(self._ap_mac)
            if ap_data is not None:
                ap_data["led_setting"] = 0
            self.async_write_ha_state()
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ap_led_disable_failed",
                translation_placeholders={"mac": self._ap_mac},
            ) from err
        self.async_write_ha_state()


class OmadaSsidSwitch(
    OmadaEntity[OmadaSiteCoordinator],
    SwitchEntity,
):
    """Switch entity to control SSID broadcast (visibility) site-wide.

    Note: This switch controls whether the SSID is broadcast (visible to clients).
    It does NOT enable/disable the wireless network itself - the network remains
    active but hidden when broadcast is disabled.

    For full enable/disable control per access point, use OmadaApSsidSwitch instead.
    """

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        coordinator: OmadaSiteCoordinator,
        site_device_id: str,
        ssid_data: dict[str, Any],
    ) -> None:
        """Initialize the SSID broadcast switch entity.

        Args:
            coordinator: Site coordinator
            site_device_id: Site device identifier (e.g., "site_12345")
            ssid_data: SSID configuration from API

        """
        super().__init__(coordinator)
        self._site_device_id = site_device_id
        self._ssid_id = ssid_data.get("ssidId", "")
        self._wlan_id = ssid_data.get("wlanId", "")
        self._ssid_name = ssid_data.get("ssidName", "Unknown SSID")

        # Determine enabled state from schedule or broadcast
        # Note: SSID can be disabled via wlanSchedule or by disabling broadcast
        self._enabled = ssid_data.get("broadcast", True) and not ssid_data.get(
            "wlanSchedule", {}
        ).get("scheduleEnable", False)

        self._attr_unique_id = (
            f"omada_open_api_{coordinator.entry_site_id}_ssid_{self._ssid_id}"
        )
        self._attr_translation_key = "ssid_broadcast"
        self._attr_translation_placeholders = {"ssid_name": self._ssid_name}
        self._attr_entity_category = None  # Make it a primary control, not config

    @property
    def device_info(self) -> DeviceInfo:
        """Return device info to link this entity to the Site device."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._site_device_id)},
        )

    @property
    def is_on(self) -> bool:
        """Return True if SSID is enabled."""
        return self._enabled

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return bool(self.coordinator.last_update_success)

    async def async_update(self) -> None:
        """Fetch current SSID state from coordinator data."""
        await super().async_update()
        ssids = self.coordinator.data.get("ssids", [])
        for ssid in ssids:
            if ssid.get("ssidId") == self._ssid_id:
                self._enabled = ssid.get("broadcast", True) and not ssid.get(
                    "wlanSchedule", {}
                ).get("scheduleEnable", False)
                break

    def _sanitize_ssid_config(self, ssid_detail: dict[str, Any]) -> dict[str, Any]:
        """Sanitize SSID config for API update.

        The API has conditional requirements:
        - If vlanSetting.mode is 0 (Default), vlanId and customConfig must not be present
        - If vlanId is used, vlanSetting must be null

        Args:
            ssid_detail: Complete SSID configuration from get_ssid_detail

        Returns:
            Sanitized config dict safe for update_ssid_basic_config

        """
        config = dict(ssid_detail)

        # Handle VLAN configuration conflicts
        vlan_setting = config.get("vlanSetting", {})
        vlan_mode = vlan_setting.get("mode", 0)

        if vlan_mode == 0:  # Default mode
            # Remove vlanId and customConfig when using default VLAN mode
            config.pop("vlanId", None)
            if "vlanSetting" in config and "customConfig" in config["vlanSetting"]:
                config["vlanSetting"].pop("customConfig", None)

        # Remove read-only or metadata fields that shouldn't be in updates
        read_only_fields = ["ssidId", "wlanId", "createTime", "updateTime"]
        for field in read_only_fields:
            config.pop(field, None)

        return config

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable the SSID."""
        try:
            # Get current SSID configuration
            ssid_detail = await self.coordinator.api_client.get_ssid_detail(
                self.coordinator.site_id, self._wlan_id, self._ssid_id
            )

            # Sanitize and update broadcast field
            config = self._sanitize_ssid_config(ssid_detail)
            config["broadcast"] = True

            await self.coordinator.api_client.update_ssid_basic_config(
                self.coordinator.site_id, self._wlan_id, self._ssid_id, config
            )
            self._enabled = True
            await self.coordinator.async_request_refresh()
        except OmadaApiError as err:
            if err.error_code in (-1005, -1007):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="ssid_permission_denied",
                    translation_placeholders={"ssid": self._ssid_name},
                ) from err
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ssid_enable_failed",
                translation_placeholders={"ssid": self._ssid_name},
            ) from err

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable the SSID."""
        try:
            # Get current SSID configuration
            ssid_detail = await self.coordinator.api_client.get_ssid_detail(
                self.coordinator.site_id, self._wlan_id, self._ssid_id
            )

            # Sanitize and update broadcast field
            config = self._sanitize_ssid_config(ssid_detail)
            config["broadcast"] = False

            await self.coordinator.api_client.update_ssid_basic_config(
                self.coordinator.site_id, self._wlan_id, self._ssid_id, config
            )
            self._enabled = False
            await self.coordinator.async_request_refresh()
        except OmadaApiError as err:
            if err.error_code in (-1005, -1007):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="ssid_permission_denied",
                    translation_placeholders={"ssid": self._ssid_name},
                ) from err
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ssid_disable_failed",
                translation_placeholders={"ssid": self._ssid_name},
            ) from err


class OmadaApSsidSwitch(
    OmadaEntity[OmadaSiteCoordinator],
    SwitchEntity,
):
    """Switch entity to enable/disable SSID on a specific AP.

    This switch controls whether the wireless network (SSID) is active on
    this specific access point. When disabled, the AP will not provide this
    SSID at all (not just hidden - completely disabled).
    """

    _attr_device_class = SwitchDeviceClass.SWITCH

    def __init__(
        self,
        coordinator: OmadaSiteCoordinator,
        ap_mac: str,
        ap_name: str,
        ssid_data: dict[str, Any],
    ) -> None:
        """Initialize the per-AP SSID switch.

        Args:
            coordinator: Site coordinator
            ap_mac: AP MAC address
            ap_name: AP device name
            ssid_data: SSID override data from API

        """
        super().__init__(coordinator)
        self._ap_mac = ap_mac
        self._ap_name = ap_name
        self._ssid_id = ssid_data.get("ssidId", "")
        self._ssid_entry_id: int = int(ssid_data.get("ssidEntryId", 0))
        self._ssid_name = ssid_data.get("ssidName", "Unknown SSID")
        self._enabled: bool = bool(ssid_data.get("ssidEnable", True))

        self._attr_unique_id = f"omada_open_api_{ap_mac}_ssid_{self._ssid_id}"
        self._attr_translation_key = "ap_ssid"
        self._attr_translation_placeholders = {"ssid_name": self._ssid_name}

    @property
    def device_info(self) -> DeviceInfo:
        """Link to AP device."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._ap_mac)},
        )

    @property
    def is_on(self) -> bool:
        """Return True if SSID is enabled on this AP."""
        return self._enabled

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return bool(self.coordinator.last_update_success)

    async def async_update(self) -> None:
        """Fetch current state from coordinator."""
        await super().async_update()
        # Refresh from coordinator data stored in "ap_ssid_overrides"
        ap_overrides = self.coordinator.data.get("ap_ssid_overrides", {})
        ap_data = ap_overrides.get(self._ap_mac, {})
        ssid_overrides = ap_data.get("ssidOverrides", [])

        for override in ssid_overrides:
            if override.get("ssidId") == self._ssid_id:
                self._enabled = override.get("ssidEnable", True)
                break

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable SSID on this AP."""
        try:
            await self.coordinator.api_client.update_ap_ssid_override(
                self.coordinator.site_id,
                self._ap_mac,
                self._ssid_entry_id,
                self._ssid_name,
                ssid_enable=True,
            )
            self._enabled = True
            await self.coordinator.async_request_refresh()
        except OmadaApiError as err:
            if err.error_code in (-1005, -1007):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="ap_ssid_permission_denied",
                    translation_placeholders={
                        "ssid": self._ssid_name,
                        "ap": self._ap_name,
                    },
                ) from err
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ap_ssid_enable_failed",
                translation_placeholders={"ssid": self._ssid_name, "ap": self._ap_name},
            ) from err

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable SSID on this AP."""
        try:
            await self.coordinator.api_client.update_ap_ssid_override(
                self.coordinator.site_id,
                self._ap_mac,
                self._ssid_entry_id,
                self._ssid_name,
                ssid_enable=False,
            )
            self._enabled = False
            await self.coordinator.async_request_refresh()
        except OmadaApiError as err:
            if err.error_code in (-1005, -1007):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="ap_ssid_permission_denied",
                    translation_placeholders={
                        "ssid": self._ssid_name,
                        "ap": self._ap_name,
                    },
                ) from err
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="ap_ssid_disable_failed",
                translation_placeholders={"ssid": self._ssid_name, "ap": self._ap_name},
            ) from err


# Band identifier to radioSetting key mapping
_BAND_TO_SETTING_KEY: dict[str, str] = {
    "2g": "radioSetting2g",
    "5g": "radioSetting5g",
    "5g1": "radioSetting5g1",
    "5g2": "radioSetting5g2",
    "6g": "radioSetting6g",
}

# Human-readable band labels used in translation placeholders
_BAND_LABELS: dict[str, str] = {
    "2g": "2.4 GHz",
    "5g": "5 GHz",
    "5g1": "5 GHz-1",
    "5g2": "5 GHz-2",
    "6g": "6 GHz",
}


class OmadaApRadioSwitch(
    OmadaEntity[OmadaSiteCoordinator],
    SwitchEntity,
):
    """Switch entity to enable/disable a Wi-Fi radio band on an AP."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        coordinator: OmadaSiteCoordinator,
        ap_mac: str,
        band: str,
        radio_setting_key: str,
    ) -> None:
        """Initialize the AP radio switch.

        Args:
            coordinator: Site coordinator providing radio config data
            ap_mac: MAC address of the AP (AA-BB-CC-DD-EE-FF format)
            band: Band identifier ("2g", "5g", "5g1", "5g2", "6g")
            radio_setting_key: API key for this band (e.g. "radioSetting2g")

        """
        super().__init__(coordinator)
        self._ap_mac = ap_mac
        self._band = band
        self._radio_setting_key = radio_setting_key

        self._attr_unique_id = f"{ap_mac}_radio_{band}"
        self._attr_translation_key = f"radio_{band}"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, ap_mac)},
        )

    def _get_radio_setting(self) -> dict[str, Any] | None:
        """Return the radio setting dict for this band, or None if unavailable."""
        if not self.coordinator.data:
            return None
        ap_config = self.coordinator.data.get("ap_radio_config", {}).get(self._ap_mac)
        if ap_config is None:
            return None
        return ap_config.get(self._radio_setting_key)  # type: ignore[no-any-return]

    @property
    def is_on(self) -> bool:
        """Return True when the radio band is enabled."""
        setting = self._get_radio_setting()
        if setting is None:
            return False
        return bool(setting.get("radioEnable", False))

    @property
    def available(self) -> bool:
        """Return True when radio config data is present and coordinator healthy."""
        if not self.coordinator.last_update_success:
            return False
        return self._get_radio_setting() is not None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable this radio band on the AP."""
        try:
            await self.coordinator.api_client.set_ap_radio_enabled(
                self.coordinator.site_id,
                self._ap_mac,
                band=self._band,
                enabled=True,
            )
            await self.coordinator.async_request_refresh()
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="radio_enable_failed",
                translation_placeholders={
                    "band": _BAND_LABELS.get(self._band, self._band),
                    "mac": self._ap_mac,
                },
            ) from err

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable this radio band on the AP."""
        try:
            await self.coordinator.api_client.set_ap_radio_enabled(
                self.coordinator.site_id,
                self._ap_mac,
                band=self._band,
                enabled=False,
            )
            await self.coordinator.async_request_refresh()
        except OmadaApiError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="radio_disable_failed",
                translation_placeholders={
                    "band": _BAND_LABELS.get(self._band, self._band),
                    "mac": self._ap_mac,
                },
            ) from err
