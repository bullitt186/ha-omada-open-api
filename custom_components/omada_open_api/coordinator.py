"""DataUpdateCoordinator for Omada Open API."""

from __future__ import annotations

import asyncio
import datetime as dt
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import OmadaApiClient, OmadaApiError
from .clients import normalize_client_mac, process_client
from .const import (
    AP_ACTIVITY_HOLD_MIN_SECONDS,
    AP_ACTIVITY_HOLD_POLLS,
    DEFAULT_ACL_SCAN_INTERVAL,
    DEFAULT_DEVICE_SCAN_INTERVAL,
    DEFAULT_FIRMWARE_CHECK_INTERVAL,
    DEFAULT_RADIO_UTIL_INTERVAL,
    DEFAULT_SSID_PASSWORD_INTERVAL,
    DEFAULT_STATS_SCAN_INTERVAL,
    DOMAIN,
    SCAN_INTERVAL,
    THREAT_HEATMAP_INTERVALS,
    THREAT_HEATMAP_SOURCE,
    UPGRADE_COOLDOWN_POLLS,
    UPGRADE_POLL_INTERVAL,
)
from .devices import process_device
from .threat_heatmap import aggregate_threat_points, compute_window

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

_LOGGER = logging.getLogger(__name__)


class PartialFailureLog:
    """Warn once per failing non-critical fetch, then log at debug level.

    Coordinators keep their data when an optional endpoint fails, so the
    failure would otherwise be logged on every poll (quality scale:
    log-when-unavailable). Recovery is logged once at info level.
    """

    def __init__(self, site_name: str) -> None:
        """Initialize the log for one site."""
        self._site_name = site_name
        self._failing: set[str] = set()

    def failed(self, key: str, msg: str, *args: object) -> None:
        """Log a failed fetch: warning the first time, debug afterwards."""
        if key in self._failing:
            _LOGGER.debug(msg, *args)
            return
        self._failing.add(key)
        _LOGGER.warning(msg, *args)

    def ok(self, key: str) -> None:
        """Mark a fetch as working; log once if it had been failing."""
        if key in self._failing:
            self._failing.discard(key)
            _LOGGER.info("Fetching %s for site %s works again", key, self._site_name)


class OmadaSiteCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator to manage fetching Omada data for a site."""

    def __init__(
        self,
        hass: HomeAssistant,
        api_client: OmadaApiClient,
        site_id: str,
        site_name: str,
        scan_interval: int = DEFAULT_DEVICE_SCAN_INTERVAL,
        enable_vpn_status: bool = True,
        enable_radio_utilization: bool = True,
        entry_site_id: str | None = None,
        enable_ssid_passwords: bool = False,
    ) -> None:
        """Initialize the coordinator.

        Args:
            hass: Home Assistant instance
            api_client: Omada API client
            site_id: Site ID to fetch data for
            site_name: Site name for logging
            scan_interval: Update interval in seconds
            enable_vpn_status: Whether to poll optional VPN status endpoints
            enable_radio_utilization: Whether to poll per-band AP radio
                utilization (only the radio utilization sensors use it)
            entry_site_id: Site ID stored in the config entry, used for unique
                IDs and the site device; differs from site_id only when the
                Fusion fallback replaced a changed site ID (defaults to site_id)
            enable_ssid_passwords: Whether to read each SSID's pre-shared key
                (one SSID detail request per SSID every 5 minutes)

        """
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{site_id}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api_client = api_client
        self.site_id = site_id
        self.entry_site_id = entry_site_id or site_id
        self.site_name = site_name
        self._partial_log = PartialFailureLog(site_name)
        self._enable_vpn_status = enable_vpn_status
        self._enable_radio_utilization = enable_radio_utilization
        self._enable_ssid_passwords = enable_ssid_passwords
        # SSID pre-shared keys, keyed by ssidId; the list endpoint omits them.
        self._ssid_passwords: dict[str, dict[str, Any]] = {}
        self._last_ssid_password_check: dt.datetime | None = None
        # Distinguish a successful empty client poll from a failed optional call.
        self._clients_fetch_ok = True
        self._unsupported_vpn_types: set[str] = set()

        # Firmware info cache — checked less frequently than device data.
        self._firmware_info: dict[str, dict[str, Any]] = {}
        self._last_firmware_check: dt.datetime | None = None

        # Radio utilization cache — fetched every DEFAULT_RADIO_UTIL_INTERVAL seconds.
        self._last_radio_util_check: dt.datetime | None = None
        self._radio_util_cache: dict[str, dict[str, Any]] = {}

        # Traffic byte counters from the last counter change — used to compute
        # rate deltas. Keyed by device MAC, value is
        # {"rx": int, "tx": int, "ts": datetime, "rx_rate": float, "tx_rate": float}
        self._prev_traffic: dict[str, dict[str, Any]] = {}

        # Upgrade polling: store normal interval so we can restore it.
        self._normal_interval = timedelta(seconds=scan_interval)
        self._upgrade_active = False
        self._upgrade_cooldown_remaining: int = 0

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from Omada controller.

        Returns:
            Dictionary with processed device data

        Raises:
            UpdateFailed: If update fails

        """
        try:
            _LOGGER.debug(
                "Fetching data for site %s (%s)", self.site_name, self.site_id
            )

            # Fetch devices
            devices_raw = await self.api_client.get_devices(self.site_id)

            # Pre-process device data for easy access by entities
            devices = {}
            device_macs = []
            for device in devices_raw:
                mac = device.get("mac")
                if mac:
                    devices[mac] = process_device(device)
                    device_macs.append(mac)

            # Fetch and merge supplementary device data
            if device_macs:
                await self._merge_uplink_info(devices, device_macs)

            _LOGGER.debug(
                "Fetched %d devices for site %s", len(devices), self.site_name
            )

            # Fetch per-band client stats for AP devices
            await self._merge_band_client_stats(devices)

            # Fetch per-band radio utilization for AP devices (cached, every 5 min)
            if self._enable_radio_utilization:
                await self._merge_ap_radio_utilization(devices)

            # Compute AP activity rates from traffic counters every poll cycle.
            # Done separately from the utilization cache so rates update every 60s
            # rather than waiting the full 5-minute utilization interval.
            await self._merge_ap_activity_rates(devices)

            # Fetch gateway temperature data
            await self._merge_gateway_temperature(devices)

            # Fetch per-AP LED setting so the AP LED switch reflects real state.
            await self._merge_ap_led_settings(devices)

            # Fetch site SSIDs (None when the list request failed)
            ssids = await self._fetch_site_ssids()

            # Fetch AP SSID overrides (per-AP SSID enable/disable)
            ap_ssid_overrides = await self._fetch_ap_ssid_overrides(devices)

            # Fetch PoE budget (per-switch totals) from dashboard
            poe_budget = await self._fetch_poe_budget()

            # Fetch PoE port information for switches
            poe_ports: dict[str, dict[str, Any]] = {}
            try:
                poe_data = await self.api_client.get_switch_ports_poe(self.site_id)
                self._partial_log.ok("PoE info")
                for port_info in poe_data:
                    # Only include ports that support PoE on switches that support PoE
                    if (
                        port_info.get("supportPoe")
                        and port_info.get("switchSupportPoe") == 1
                    ):
                        switch_mac = port_info.get("switchMac", "")
                        port_num = port_info.get("port", 0)
                        key = f"{switch_mac}_{port_num}"
                        poe_ports[key] = {
                            "switch_mac": switch_mac,
                            "switch_name": port_info.get("switchName", ""),
                            "port": port_num,
                            "port_name": port_info.get("portName", f"Port {port_num}"),
                            "poe_enabled": port_info.get("poe", 0) == 1,
                            "power": port_info.get("power", 0.0),
                            "voltage": port_info.get("voltage", 0.0),
                            "current": port_info.get("current", 0.0),
                            "poe_status": port_info.get("poeStatus", 0.0),
                            "pd_class": port_info.get("pdClass", ""),
                            "poe_display_type": port_info.get("poeDisplayType", -1),
                            "connected_status": port_info.get("connectedStatus", 1),
                        }
                _LOGGER.debug(
                    "Fetched %d PoE-capable ports for site %s",
                    len(poe_ports),
                    self.site_name,
                )
            except OmadaApiError as err:
                self._partial_log.failed(
                    "PoE info",
                    "Failed to fetch PoE info for site %s: %s",
                    self.site_name,
                    err,
                )
                # Continue without PoE info - not critical

            # Fetch all active clients and map them to devices
            all_clients = await self._fetch_site_clients()
            self._assign_clients_to_devices(devices, all_clients)
            # Index once per coordinator update: avoids N*M scans when a
            # large deployment has hundreds of presence-only tracker entities.
            client_index = {
                normalize_client_mac(client["mac"]): client
                for client in all_clients
                if isinstance(client.get("mac"), str)
            }

            # Stamp has_wired_ports flag for switches (confirmed via API) and gateways.
            await self._stamp_wired_ports_flags(devices)

            # Adjust polling rate based on upgrade state (before firmware
            # info so a cooldown-triggered cache reset takes effect this cycle).
            self._adjust_polling_for_upgrades(devices)

            # Fetch firmware info periodically (every 30 min by default).
            await self._maybe_refresh_firmware_info(devices)

            return {
                "devices": devices,
                "firmware_info": self._firmware_info,
                "poe_budget": poe_budget,
                "poe_ports": poe_ports,
                "ssids": ssids or [],
                "ssid_passwords": await self._maybe_refresh_ssid_passwords(ssids),
                "ap_ssid_overrides": ap_ssid_overrides,
                "wan_status": await self._fetch_wan_status(devices),
                "vpn_status": (
                    await self._fetch_vpn_status() if self._enable_vpn_status else {}
                ),
                "all_clients": all_clients,
                "client_index": client_index,
                "clients_poll_ok": self._clients_fetch_ok,
                "site_id": self.site_id,
                "site_name": self.site_name,
                "ap_radio_config": await self._fetch_ap_radio_config(devices),
                "wlan_optimization": await self._fetch_wlan_optimization(),
                "site_led_enabled": await self._fetch_site_led_enabled(),
            }

        except OmadaApiError as err:
            raise UpdateFailed(
                f"Error fetching data for site {self.site_name}: {err}"
            ) from err

    def start_upgrade_polling(self) -> None:
        """Activate fast polling after an upgrade has been initiated.

        Called from ``OmadaDeviceUpdateEntity.async_install`` so that
        fast polling starts immediately rather than waiting for the
        next scheduled poll to detect the status change.
        """
        if not self._upgrade_active:
            self._upgrade_active = True
            self.update_interval = timedelta(  # pylint: disable=attribute-defined-outside-init
                seconds=UPGRADE_POLL_INTERVAL
            )
            _LOGGER.info(
                "Upgrade initiated in site %s — polling every %ds",
                self.site_name,
                UPGRADE_POLL_INTERVAL,
            )

    def _adjust_polling_for_upgrades(
        self,
        devices: dict[str, dict[str, Any]],
    ) -> None:
        """Switch to fast polling while any device is upgrading.

        Restores the normal interval once all upgrades finish.

        Args:
            devices: Processed device dict keyed by MAC.

        """
        # detailStatus 12 = Upgrading, 13 = Rebooting.
        any_upgrading = any(
            dev.get("detail_status") in (12, 13) for dev in devices.values()
        )

        if any_upgrading:
            # Reset cooldown whenever an upgrade is actively running.
            self._upgrade_cooldown_remaining = 0
            if not self._upgrade_active:
                self._upgrade_active = True
                self.update_interval = timedelta(  # pylint: disable=attribute-defined-outside-init
                    seconds=UPGRADE_POLL_INTERVAL
                )
                _LOGGER.info(
                    "Device upgrade detected in site %s — polling every %ds",
                    self.site_name,
                    UPGRADE_POLL_INTERVAL,
                )
        elif self._upgrade_active:
            # Upgrades stopped — use a cooldown to keep fast polling
            # while the controller registers the new firmware version.
            if self._upgrade_cooldown_remaining == 0:
                # First poll after upgrade finished — start cooldown.
                self._upgrade_cooldown_remaining = UPGRADE_COOLDOWN_POLLS
                self._last_firmware_check = None
                _LOGGER.info(
                    "Upgrades finished in site %s — cooldown %d polls",
                    self.site_name,
                    UPGRADE_COOLDOWN_POLLS,
                )
            else:
                self._upgrade_cooldown_remaining -= 1

            if self._upgrade_cooldown_remaining <= 0:
                # Cooldown complete — restore normal polling.
                self._upgrade_active = False
                self._upgrade_cooldown_remaining = 0
                self.update_interval = self._normal_interval  # pylint: disable=attribute-defined-outside-init
                _LOGGER.info(
                    "Upgrade cooldown finished in site %s — restoring normal polling",
                    self.site_name,
                )

    async def _maybe_refresh_ssid_passwords(
        self, ssids: list[dict[str, Any]] | None
    ) -> dict[str, dict[str, Any]]:
        """Return SSID pre-shared keys, re-read every DEFAULT_SSID_PASSWORD_INTERVAL.

        The SSID list endpoint never includes the key, so each SSID's detail
        endpoint is read. Off unless enabled in the options. A failed read
        (of the SSID list or of a detail) keeps the last known value; only an
        SSID missing from a successful list is dropped.
        """
        if not self._enable_ssid_passwords:
            return {}
        if ssids is None:
            # The SSID list request failed: keep every key and retry next poll.
            return self._ssid_passwords
        now = dt_util.utcnow()
        if (
            self._last_ssid_password_check is not None
            and (now - self._last_ssid_password_check).total_seconds()
            < DEFAULT_SSID_PASSWORD_INTERVAL
        ):
            return self._ssid_passwords

        current: dict[str, dict[str, Any]] = {}
        for ssid in ssids:
            ssid_id = ssid.get("ssidId")
            wlan_id = ssid.get("wlanId")
            if not ssid_id or not wlan_id:
                continue
            try:
                detail = await self.api_client.get_ssid_detail(
                    self.site_id, wlan_id, ssid_id
                )
                self._partial_log.ok("SSID passwords")
            except (OmadaApiError, TimeoutError) as err:
                self._partial_log.failed(
                    "SSID passwords",
                    "Failed to read SSID passwords for site %s: %s",
                    self.site_name,
                    err,
                )
                if ssid_id in self._ssid_passwords:
                    current[ssid_id] = self._ssid_passwords[ssid_id]
                continue
            psk = detail.get("pskSetting") or {}
            current[ssid_id] = {
                "ssid": detail.get("name") or ssid.get("ssidName"),
                "password": psk.get("securityKey") or None,
                "security": detail.get("security"),
                "hidden": detail.get("broadcast") is False,
                "guest": bool(detail.get("guestNetEnable")),
                "wlan_id": wlan_id,
                "wlan_name": ssid.get("wlanName"),
            }

        self._ssid_passwords = current
        self._last_ssid_password_check = now
        return current

    async def _maybe_refresh_firmware_info(
        self,
        devices: dict[str, dict[str, Any]],
    ) -> None:
        """Refresh firmware info if the check interval has elapsed.

        Queries the firmware endpoint for every known device — the
        device-list endpoint never reports whether an upgrade is
        needed, so the per-device ``latest-firmware-info`` endpoint is
        the only reliable signal.  Stale cache entries for devices
        that have disappeared from the network are removed.

        Args:
            devices: Processed device dict keyed by MAC.

        """
        now = dt_util.utcnow()
        if (
            self._last_firmware_check is not None
            and (now - self._last_firmware_check).total_seconds()
            < DEFAULT_FIRMWARE_CHECK_INTERVAL
        ):
            return

        _LOGGER.debug(
            "Refreshing firmware info for %d devices in site %s",
            len(devices),
            self.site_name,
        )

        for mac in devices:
            try:
                info = await self.api_client.get_firmware_info(self.site_id, mac)
                self._firmware_info[mac] = info
                self._partial_log.ok("firmware info")
            except OmadaApiError as err:
                _LOGGER.debug("Could not fetch firmware info for %s: %s", mac, err)
                # Keep stale data if present; otherwise skip this device.
            except TimeoutError:
                # Controllers without internet time out for every device; stop
                # this round and retry after the interval instead of blocking
                # (and failing) the site refresh on each poll (GH #159).
                self._partial_log.failed(
                    "firmware info",
                    "Timed out fetching firmware info in site %s; next check in %d s",
                    self.site_name,
                    DEFAULT_FIRMWARE_CHECK_INTERVAL,
                )
                break

        # Remove cached entries for devices no longer present in the network.
        stale_macs = set(self._firmware_info) - set(devices)
        for mac in stale_macs:
            del self._firmware_info[mac]

        self._last_firmware_check = now
        _LOGGER.debug(
            "Firmware info refreshed for site %s (%d devices)",
            self.site_name,
            len(self._firmware_info),
        )

    async def _fetch_site_clients(
        self,
    ) -> list[dict[str, Any]]:
        """Fetch all active clients for the site.

        Returns a lightweight list of client dicts suitable for
        attribution on client-counting sensors.

        Returns:
            List of client dicts with name, mac, ip, wireless, and
            connected device MAC fields.

        """
        all_clients: list[dict[str, Any]] = []
        try:
            # scope=1 (online) avoids controller warnings for offline
            # clients missing wifiMode.  The active check below is kept
            # as defence-in-depth.
            raw_clients = await self.api_client.get_all_clients(
                self.site_id, scope=1, page_size=1000
            )
            self._partial_log.ok("clients")
            for client in raw_clients:
                if not client.get("active", False):
                    continue
                all_clients.append(
                    {
                        "name": (
                            client.get("name")
                            or client.get("hostName")
                            or client.get("mac", "Unknown")
                        ),
                        "mac": client.get("mac", ""),
                        "ip": client.get("ip", ""),
                        "host_name": client.get("hostName"),
                        "ssid": client.get("ssid"),
                        "channel": client.get("channel"),
                        "vendor": client.get("vendor"),
                        "device_type": client.get("deviceType"),
                        "os_name": client.get("osName"),
                        "wireless": client.get("wireless", False),
                        "radio_id": client.get("radioId"),
                        "rssi": client.get("rssi"),
                        "snr": client.get("snr"),
                        "signal_level": client.get("signalLevel"),
                        "guest": client.get("guest", False),
                        "ap_mac": client.get("apMac"),
                        "switch_mac": client.get("switchMac"),
                        "gateway_mac": client.get("gatewayMac"),
                    }
                )
            self._clients_fetch_ok = True
            _LOGGER.debug(
                "Fetched %d active clients for site %s",
                len(all_clients),
                self.site_name,
            )
        except OmadaApiError as err:
            # Preserve unknown/unavailable instead of incorrectly reporting
            # every active client as away when only this endpoint fails.
            self._clients_fetch_ok = False
            self._partial_log.failed(
                "clients",
                "Failed to fetch clients for site %s: %s",
                self.site_name,
                err,
            )
        return all_clients

    @staticmethod
    def _assign_clients_to_devices(
        devices: dict[str, dict[str, Any]],
        all_clients: list[dict[str, Any]],
    ) -> None:
        """Assign each client to its connected device.

        Populates ``connected_clients`` list on each device dict.

        Args:
            devices: Processed devices dict keyed by MAC.
            all_clients: Flat list of lightweight client dicts.

        """
        # Initialise empty lists.
        for dev in devices.values():
            dev["connected_clients"] = []

        for client in all_clients:
            # Determine which device owns this client.
            # Priority: AP (wireless) → switch → gateway.
            #
            # Gateway wired_clients semantics (issue #15):
            #   A wired client plugged directly into a gateway LAN port will
            #   have gateway_mac set and switch_mac absent, so it lands in the
            #   gateway bucket.  A client that reaches the network through a
            #   downstream switch will have switch_mac set instead and is
            #   therefore counted on the switch, NOT the gateway.  The gateway
            #   wired_clients sensor therefore correctly reflects only
            #   direct-LAN connections and shows 0 when all wired clients
            #   are behind a switch — this is expected, not a bug.
            if client.get("wireless") and client.get("ap_mac"):
                parent = client["ap_mac"]
            elif client.get("switch_mac"):
                parent = client["switch_mac"]
            elif client.get("gateway_mac"):
                parent = client["gateway_mac"]
            else:
                continue

            if parent in devices:
                devices[parent]["connected_clients"].append(client)

    async def _merge_uplink_info(
        self,
        devices: dict[str, dict[str, Any]],
        device_macs: list[str],
    ) -> None:
        """Fetch and merge uplink information into device data."""
        try:
            uplink_info_list = await self.api_client.get_device_uplink_info(
                self.site_id, device_macs
            )
            self._partial_log.ok("uplink info")

            for uplink_info in uplink_info_list:
                device_mac = uplink_info.get(
                    "deviceMac"
                )  # Note: API returns deviceMac not mac
                uplink_device_mac = uplink_info.get("uplinkDeviceMac")
                uplink_device_name = uplink_info.get("uplinkDeviceName")

                if device_mac and device_mac in devices:
                    devices[device_mac]["uplink_device_mac"] = uplink_device_mac
                    devices[device_mac]["uplink_device_name"] = uplink_device_name
                    devices[device_mac]["uplink_device_port"] = uplink_info.get(
                        "uplinkDevicePort"
                    )
                    devices[device_mac]["link_speed"] = uplink_info.get("linkSpeed")
                    devices[device_mac]["duplex"] = uplink_info.get("duplex")

        except OmadaApiError as err:
            self._partial_log.failed(
                "uplink info",
                "Failed to fetch uplink info for site %s: %s",
                self.site_name,
                err,
            )
            # Continue without uplink info - not critical

    async def _merge_band_client_stats(
        self,
        devices: dict[str, dict[str, Any]],
    ) -> None:
        """Fetch and merge per-band client counts for AP devices."""
        ap_macs = [
            mac for mac, dev in devices.items() if dev.get("type", "").lower() == "ap"
        ]
        if not ap_macs:
            return

        try:
            client_stats = await self.api_client.get_device_client_stats(
                self.site_id, ap_macs
            )
            self._partial_log.ok("per-band client stats")
            for stat in client_stats:
                mac = stat.get("mac")
                if mac and mac in devices:
                    devices[mac]["client_num"] = stat.get("clientNum", 0)
                    devices[mac]["client_num_2g"] = stat.get("clientNum2g", 0)
                    devices[mac]["client_num_5g"] = stat.get("clientNum5g", 0)
                    if "clientNum5g2" in stat:
                        devices[mac]["client_num_5g2"] = stat["clientNum5g2"]
                    if "clientNum6g" in stat:
                        devices[mac]["client_num_6g"] = stat["clientNum6g"]
                    # AP has confirmed wireless radio — stamp the flag.
                    devices[mac]["has_wireless_radio"] = True
        except OmadaApiError as err:
            self._partial_log.failed(
                "per-band client stats",
                "Failed to fetch per-band client stats for site %s: %s",
                self.site_name,
                err,
            )
            # Continue without per-band stats - not critical

    async def _merge_ap_radio_utilization(
        self,
        devices: dict[str, dict[str, Any]],
    ) -> None:
        """Fetch and merge per-band radio utilization for AP devices.

        Results are cached for DEFAULT_RADIO_UTIL_INTERVAL seconds to avoid
        one API call per AP on every coordinator update.

        Args:
            devices: Processed devices dict keyed by MAC.

        """
        ap_macs = [
            mac for mac, dev in devices.items() if dev.get("type", "").lower() == "ap"
        ]
        if not ap_macs:
            return

        now = dt_util.utcnow()
        if (
            self._last_radio_util_check is not None
            and (now - self._last_radio_util_check).total_seconds()
            < DEFAULT_RADIO_UTIL_INTERVAL
        ):
            for ap_mac in ap_macs:
                cached = self._radio_util_cache.get(ap_mac)
                if cached:
                    devices[ap_mac].update(cached)
            return

        band_map = {"wp2g": "2g", "wp5g": "5g", "wp5g2": "5g2", "wp6g": "6g"}

        for ap_mac in ap_macs:
            try:
                radio_data = await self.api_client.get_ap_radios(self.site_id, ap_mac)
                self._partial_log.ok(f"radio info for AP {ap_mac}")
                cached_values: dict[str, Any] = {}
                for band_key, suffix in band_map.items():
                    band = radio_data.get(band_key)
                    if band and band.get("actualChannel") != "":
                        cached_values[f"radio_tx_util_{suffix}"] = band.get("txUtil")
                        cached_values[f"radio_rx_util_{suffix}"] = band.get("rxUtil")
                        cached_values[f"radio_inter_util_{suffix}"] = band.get(
                            "interUtil"
                        )
                        cached_values[f"radio_busy_util_{suffix}"] = band.get(
                            "busyUtil"
                        )
                        cached_values[f"radio_channel_{suffix}"] = band.get(
                            "actualChannel"
                        )
                        cached_values[f"radio_bandwidth_{suffix}"] = band.get(
                            "bandWidth"
                        )
                        cached_values[f"radio_tx_power_{suffix}"] = band.get("txPower")

                if cached_values:
                    self._radio_util_cache[ap_mac] = cached_values
                    devices[ap_mac].update(cached_values)

            except OmadaApiError as err:
                self._partial_log.failed(
                    f"radio info for AP {ap_mac}",
                    "Failed to fetch radio info for AP %s in site %s: %s",
                    ap_mac,
                    self.site_name,
                    err,
                )
                cached = self._radio_util_cache.get(ap_mac)
                if cached:
                    devices[ap_mac].update(cached)

        # Remove cache entries for APs no longer present.
        self._radio_util_cache = {
            ap_mac: cached
            for ap_mac, cached in self._radio_util_cache.items()
            if ap_mac in ap_macs
        }

        self._last_radio_util_check = now

    async def _merge_ap_activity_rates(
        self,
        devices: dict[str, dict[str, Any]],
    ) -> None:
        """Fetch cumulative traffic counters for APs and compute MB/s rates.

        Runs on every coordinator poll (not cached) so rates update each cycle
        rather than waiting for the 5-minute radio utilization cache to expire.

        Args:
            devices: Processed devices dict keyed by MAC.

        """
        traffic_band_keys = [
            "radioTraffic2g",
            "radioTraffic5g",
            "radioTraffic5g2",
            "radioTraffic6g",
        ]
        now = dt_util.utcnow()

        ap_macs = [
            mac for mac, dev in devices.items() if dev.get("type", "").lower() == "ap"
        ]
        for ap_mac in ap_macs:
            try:
                radio_data = await self.api_client.get_ap_radios(self.site_id, ap_mac)
                total_rx = sum(
                    (radio_data.get(k) or {}).get("rx", 0) for k in traffic_band_keys
                )
                total_tx = sum(
                    (radio_data.get(k) or {}).get("tx", 0) for k in traffic_band_keys
                )
                self._compute_and_store_rate(devices, ap_mac, total_rx, total_tx, now)
            except OmadaApiError as err:
                _LOGGER.debug(
                    "Failed to fetch traffic counters for AP %s in site %s: %s",
                    ap_mac,
                    self.site_name,
                    err,
                )

    def _compute_and_store_rate(
        self,
        devices: dict[str, dict[str, Any]],
        mac: str,
        total_rx: int,
        total_tx: int,
        now: dt.datetime,
    ) -> None:
        """Compute RX/TX rates from cumulative byte counters and store in device data.

        On first call (no prior data) rates are not set.
        On counter rollback (device reboot) rates are reset to 0.

        Some controllers advance the AP counters less often than the coordinator
        polls. Unchanged counters therefore keep the last published rate and the
        baseline, so the next change is divided by the time since the previous
        change. Counters unchanged for longer than the hold window report 0.

        Args:
            devices: Processed devices dict (mutated in-place).
            mac: Device MAC address.
            total_rx: Cumulative RX bytes at this poll.
            total_tx: Cumulative TX bytes at this poll.
            now: Current timestamp.

        """
        prev = self._prev_traffic.get(mac)
        rx_rate: float | None = None
        tx_rate: float | None = None
        if prev is not None:
            elapsed = (now - prev["ts"]).total_seconds()
            if elapsed <= 0:
                return
            delta_rx = total_rx - prev["rx"]
            delta_tx = total_tx - prev["tx"]
            if delta_rx < 0 or delta_tx < 0:
                # Counter rollback — device rebooted.
                rx_rate = tx_rate = 0.0
            elif delta_rx == 0 and delta_tx == 0:
                hold_window = max(
                    self._normal_interval.total_seconds() * AP_ACTIVITY_HOLD_POLLS,
                    AP_ACTIVITY_HOLD_MIN_SECONDS,
                )
                if elapsed < hold_window:
                    # Counters not refreshed yet — keep last rate and baseline.
                    devices[mac]["rx_rate_mbps"] = prev["rx_rate"]
                    devices[mac]["tx_rate_mbps"] = prev["tx_rate"]
                    return
                rx_rate = tx_rate = 0.0
            else:
                rx_rate = round(delta_rx / elapsed / 1_000_000, 4)
                tx_rate = round(delta_tx / elapsed / 1_000_000, 4)
            devices[mac]["rx_rate_mbps"] = rx_rate
            devices[mac]["tx_rate_mbps"] = tx_rate
        # Store current counters as the new baseline.
        self._prev_traffic[mac] = {
            "rx": total_rx,
            "tx": total_tx,
            "ts": now,
            "rx_rate": rx_rate or 0.0,
            "tx_rate": tx_rate or 0.0,
        }

    async def _merge_gateway_temperature(
        self,
        devices: dict[str, dict[str, Any]],
    ) -> None:
        """Fetch and merge temperature data for gateway devices."""
        gateway_macs = [
            mac
            for mac, dev in devices.items()
            if dev.get("type", "").lower() == "gateway"
        ]
        if not gateway_macs:
            return

        for gateway_mac in gateway_macs:
            try:
                gateway_info = await self.api_client.get_gateway_info(
                    self.site_id, gateway_mac
                )
                # Temperature field may be None if not supported by hardware
                temp = gateway_info.get("temp")
                if temp is not None:
                    devices[gateway_mac]["temperature"] = temp
                    _LOGGER.debug(
                        "Gateway %s temperature: %s°C",
                        gateway_mac,
                        temp,
                    )
            except OmadaApiError as err:
                _LOGGER.debug(
                    "Failed to fetch temperature for gateway %s: %s",
                    gateway_mac,
                    err,
                )
                # Continue without temperature - not critical

    async def _fetch_site_ssids(self) -> list[dict[str, Any]] | None:
        """Fetch SSIDs for the site.

        Returns:
            List of SSID configurations, or None when the request failed
            (an empty list means the site has no SSIDs).

        """
        try:
            # Use comprehensive method to get ALL SSIDs from all WLAN groups
            ssids = await self.api_client.get_site_ssids_comprehensive(self.site_id)
            self._partial_log.ok("SSIDs")
        except OmadaApiError as err:
            self._partial_log.failed(
                "SSIDs",
                "Failed to fetch SSIDs for site %s: %s (error_code: %s)",
                self.site_name,
                err,
                getattr(err, "error_code", "unknown"),
            )
            _LOGGER.debug(
                "SSID fetch error details for site %s",
                self.site_name,
                exc_info=True,
            )
            return None

        if ssids:
            _LOGGER.debug(
                "Successfully fetched %d SSIDs for site %s: %s",
                len(ssids),
                self.site_name,
                [s.get("name", f"ID:{s.get('id', 'unknown')}") for s in ssids],
            )
        else:
            _LOGGER.info(
                "No SSIDs returned for site %s — site may have no configured wireless networks",
                self.site_name,
            )
        return ssids

    async def _fetch_ap_ssid_overrides(
        self, devices: dict[str, dict[str, Any]]
    ) -> dict[str, Any]:
        """Fetch SSID override configuration for all APs.

        Args:
            devices: Dictionary of devices keyed by MAC

        Returns:
            Dictionary keyed by AP MAC with override data:
            {
                "AP-MAC-1": {
                    "ssidOverrides": [...]
                },
                ...
            }

        """
        ap_overrides = {}

        for mac, device in devices.items():
            if device.get("type") == "ap":
                try:
                    overrides = await self.api_client.get_ap_ssid_overrides(
                        self.site_id, mac
                    )
                    self._partial_log.ok(f"SSID overrides for AP {mac}")
                    ap_overrides[mac] = overrides
                    _LOGGER.debug(
                        "Fetched SSID overrides for AP %s (%s): %d SSIDs",
                        device.get("name", mac),
                        mac,
                        len(overrides.get("ssidOverrides", [])),
                    )
                except OmadaApiError as err:
                    self._partial_log.failed(
                        f"SSID overrides for AP {mac}",
                        "Failed to fetch SSID overrides for AP %s: %s (error_code: %s)",
                        device.get("name", mac),
                        err,
                        getattr(err, "error_code", "unknown"),
                    )
                    # Continue without overrides for this AP - not critical

        _LOGGER.debug(
            "Fetched SSID overrides for %d APs in site %s",
            len(ap_overrides),
            self.site_name,
        )
        return ap_overrides

    async def _fetch_poe_budget(self) -> dict[str, dict[str, Any]]:
        """Fetch per-switch PoE budget data from the dashboard endpoint.

        Returns:
            Dictionary keyed by switch MAC with budget metrics.

        """
        poe_budget: dict[str, dict[str, Any]] = {}
        try:
            poe_usage = await self.api_client.get_poe_usage(self.site_id)
            self._partial_log.ok("PoE usage")
            for switch_info in poe_usage:
                switch_mac = switch_info.get("mac", "")
                if switch_mac:
                    poe_budget[switch_mac] = {
                        "mac": switch_mac,
                        "name": switch_info.get("name", ""),
                        "port_num": switch_info.get("portNum", 0),
                        "total_power": switch_info.get("totalPower", 0),
                        "total_power_used": switch_info.get("totalPowerUsed", 0),
                        "total_percent_used": switch_info.get("totalPercentUsed", 0.0),
                    }
            _LOGGER.debug(
                "Fetched PoE budget for %d switches in site %s",
                len(poe_budget),
                self.site_name,
            )
        except OmadaApiError as err:
            self._partial_log.failed(
                "PoE usage",
                "Failed to fetch PoE usage for site %s: %s",
                self.site_name,
                err,
            )
            # Continue without PoE budget - not critical
        return poe_budget

    async def _fetch_wan_status(
        self, devices: dict[str, dict[str, Any]]
    ) -> dict[str, list[dict[str, Any]]]:
        """Fetch WAN port status for all gateway devices.

        Args:
            devices: Dictionary of processed device data keyed by MAC.

        Returns:
            Dictionary keyed by gateway MAC with list of WAN port dicts.

        """
        wan_status: dict[str, list[dict[str, Any]]] = {}
        gateway_macs = [
            mac
            for mac, dev in devices.items()
            if dev.get("type", "").lower() == "gateway"
        ]
        if not gateway_macs:
            return wan_status

        for gateway_mac in gateway_macs:
            try:
                ports = await self.api_client.get_gateway_wan_status(
                    self.site_id, gateway_mac
                )
                self._partial_log.ok(f"WAN status for gateway {gateway_mac}")
                wan_status[gateway_mac] = ports
                _LOGGER.debug(
                    "Fetched %d WAN port(s) for gateway %s",
                    len(ports),
                    gateway_mac,
                )
            except OmadaApiError as err:
                self._partial_log.failed(
                    f"WAN status for gateway {gateway_mac}",
                    "Failed to fetch WAN status for gateway %s: %s",
                    gateway_mac,
                    err,
                )
                # Continue without WAN status - not critical

        return wan_status

    async def _fetch_vpn_status(self) -> dict[str, list[dict[str, Any]]]:
        """Fetch VPN status across all VPN types.

        Returns:
            Dictionary with keys "s2s", "server", "client", each containing
            a list of VPN tunnel/connection status dicts.

        """
        vpn_status: dict[str, list[dict[str, Any]]] = {}
        fetchers = {
            "s2s": self.api_client.get_vpn_s2s_stats,
            "server": self.api_client.get_vpn_server_stats,
            "client": self.api_client.get_vpn_client_stats,
        }

        for vpn_type, fetch in fetchers.items():
            try:
                vpn_status[vpn_type] = await fetch(self.site_id)
                self._partial_log.ok(f"{vpn_type} VPN stats")
            except OmadaApiError as err:
                vpn_status[vpn_type] = []
                # HTTP 400 means the controller rejected every request for
                # this VPN type. The API client retries it hourly; warn only
                # once until it recovers. See GH #63.
                if err.http_status != 400:
                    self._partial_log.failed(
                        f"{vpn_type} VPN stats",
                        "Failed to fetch %s VPN stats: %s",
                        vpn_type,
                        err,
                    )
                elif vpn_type not in self._unsupported_vpn_types:
                    self._unsupported_vpn_types.add(vpn_type)
                    _LOGGER.warning(
                        "%s VPN stats are not supported by this controller; "
                        "retrying hourly",
                        vpn_type,
                    )
            else:
                if vpn_type in self._unsupported_vpn_types:
                    self._unsupported_vpn_types.discard(vpn_type)
                    _LOGGER.info("%s VPN stats are available again", vpn_type)

        await self._fetch_vpn_peers(vpn_status)

        return vpn_status

    async def _fetch_vpn_peers(
        self, vpn_status: dict[str, list[dict[str, Any]]]
    ) -> None:
        """Fetch per-peer/per-client stats for S2S and server VPN tunnels.

        Each tunnel with connected peers is enriched in place with a
        ``"peers"`` list. A failure fetching any single tunnel's peers is
        logged and skipped so the rest of the VPN status is preserved.

        Args:
            vpn_status: Mutable VPN status dict (mutated in place).

        """
        for tunnel in vpn_status.get("s2s", []):
            tunnel_id = str(tunnel.get("id", ""))
            try:
                tunnel["peers"] = await self.api_client.get_vpn_s2s_peers(
                    self.site_id, tunnel_id
                )
                self._partial_log.ok(f"peers for S2S tunnel {tunnel_id}")
            except OmadaApiError as err:
                self._partial_log.failed(
                    f"peers for S2S tunnel {tunnel_id}",
                    "Failed to fetch peers for S2S tunnel %s: %s",
                    tunnel_id,
                    err,
                )

        for server in vpn_status.get("server", []):
            tunnel_id = str(server.get("id", ""))
            try:
                server["peers"] = await self.api_client.get_vpn_server_clients(
                    self.site_id, tunnel_id
                )
                self._partial_log.ok(f"clients for VPN server {tunnel_id}")
            except OmadaApiError as err:
                self._partial_log.failed(
                    f"clients for VPN server {tunnel_id}",
                    "Failed to fetch clients for VPN server %s: %s",
                    tunnel_id,
                    err,
                )

    async def _fetch_ap_radio_config(
        self, devices: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """Fetch radio configuration for all online AP devices.

        Args:
            devices: Processed devices dict keyed by MAC.

        Returns:
            Dictionary keyed by AP MAC with radio config data.

        """
        ap_radio_config: dict[str, dict[str, Any]] = {}
        for mac, device in devices.items():
            if device.get("type", "").lower() != "ap":
                continue
            try:
                config = await self.api_client.get_ap_radio_config(self.site_id, mac)
                if config:
                    ap_radio_config[mac] = config
            except OmadaApiError as err:
                _LOGGER.debug(
                    "Failed to fetch radio config for AP %s in site %s: %s",
                    mac,
                    self.site_name,
                    err,
                )
        return ap_radio_config

    async def _merge_ap_led_settings(self, devices: dict[str, dict[str, Any]]) -> None:
        """Fetch and merge each AP's LED setting into its device entry.

        Args:
            devices: Processed devices dict keyed by MAC (mutated in place).

        """
        for mac, device in devices.items():
            if device.get("type", "").lower() != "ap":
                continue
            try:
                config = await self.api_client.get_ap_led_setting(self.site_id, mac)
                led_setting = config.get("ledSetting")
                if led_setting is not None:
                    device["led_setting"] = led_setting
            except OmadaApiError as err:
                _LOGGER.debug(
                    "Failed to fetch LED setting for AP %s in site %s: %s",
                    mac,
                    self.site_name,
                    err,
                )

    async def _fetch_wlan_optimization(self) -> dict[str, Any] | None:
        """Fetch WLAN optimization status for the site.

        Returns:
            Dict with status, beforeIndex, afterIndex — or None on failure.

        """
        try:
            return await self.api_client.get_wlan_optimization_status(self.site_id)
        except OmadaApiError as err:
            _LOGGER.debug(
                "Failed to fetch WLAN optimization status for site %s: %s",
                self.site_name,
                err,
            )
            return None

    async def _fetch_site_led_enabled(self) -> bool | None:
        """Fetch the site-wide LED setting.

        Returns:
            True or False for the LED setting, or None on failure.

        """
        try:
            result = await self.api_client.get_led_setting(self.site_id)
        except OmadaApiError as err:
            _LOGGER.debug(
                "Failed to fetch LED setting for site %s: %s",
                self.site_name,
                err,
            )
            return None
        return bool(result.get("enable", False))

    async def _stamp_wired_ports_flags(
        self,
        devices: dict[str, dict[str, Any]],
    ) -> None:
        """Stamp has_wired_ports=True on devices confirmed to have wired ports.

        Calls get_switch_port_details to identify switch MACs.  Gateway
        devices always have wired ports (WAN/LAN), so they are stamped
        unconditionally.

        Args:
            devices: Processed devices dict keyed by MAC (mutated in-place).

        """
        # Stamp gateways unconditionally — they always have LAN/WAN ports.
        for mac, device in devices.items():
            if device.get("type", "").lower() == "gateway":
                devices[mac]["has_wired_ports"] = True

        # Query the API for confirmed switch port data.
        try:
            switch_details = await self.api_client.get_switch_port_details(self.site_id)
            for entry in switch_details:
                sw_mac: str | None = entry.get("mac")
                if sw_mac and sw_mac in devices:
                    devices[sw_mac]["has_wired_ports"] = True
        except Exception:
            _LOGGER.debug(
                "Could not fetch switch port details for site %s — skipping "
                "has_wired_ports stamping for switches",
                self.site_name,
            )


class OmadaWanSpeedTestCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator for the latest WAN speed-test results of one gateway."""

    def __init__(
        self,
        hass: HomeAssistant,
        api_client: OmadaApiClient,
        site_id: str,
        gateway_mac: str,
    ) -> None:
        """Initialize the gateway speed-test coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{site_id}_{gateway_mac}_wan_speed_test",
            update_interval=timedelta(minutes=5),
        )
        self.api_client = api_client
        self.site_id = site_id
        self.gateway_mac = gateway_mac

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch the latest persisted speed-test result and actionable ports."""
        try:
            ports, active_result = await asyncio.gather(
                self.api_client.get_gateway_wan_speed_test_ports(
                    self.site_id, self.gateway_mac
                ),
                self.api_client.get_gateway_wan_speed_test_result(
                    self.site_id, self.gateway_mac
                ),
            )
            results = await asyncio.gather(
                *(
                    self.api_client.get_gateway_wan_speed_test_history(
                        self.site_id, self.gateway_mac, port_uuid
                    )
                    for port in ports
                    if (port_uuid := port.get("portUuid"))
                )
            )
            return {
                "ports": ports,
                "portSpeedResults": [result for result in results if result],
                "activePortResults": active_result.get("portSpeedResults", []),
            }
        except OmadaApiError as err:
            raise UpdateFailed(
                f"Error fetching WAN speed-test result for gateway {self.gateway_mac}: {err}"
            ) from err


class OmadaAclCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Coordinator for the gateway ACL rules of one site.

    Data maps the rule ID to the rule as returned by the controller.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        api_client: OmadaApiClient,
        site_id: str,
        site_name: str,
        scan_interval: int = DEFAULT_ACL_SCAN_INTERVAL,
        entry_site_id: str | None = None,
    ) -> None:
        """Initialize the gateway ACL coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry_site_id or site_id}_gateway_acls",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api_client = api_client
        self.site_id = site_id
        self.entry_site_id = entry_site_id or site_id
        self.site_name = site_name

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        """Fetch all gateway ACL rules of the site."""
        try:
            rules = await self.api_client.get_gateway_acls(self.site_id)
        except OmadaApiError as err:
            raise UpdateFailed(
                f"Error fetching gateway ACLs for site {self.site_name}: {err}"
            ) from err
        return {rule["id"]: rule for rule in rules if rule.get("id")}


class OmadaClientCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator for Omada network clients."""

    def __init__(
        self,
        hass: HomeAssistant,
        api_client: OmadaApiClient,
        site_id: str,
        site_name: str,
        selected_client_macs: list[str],
        scan_interval: int = SCAN_INTERVAL,
        disconnect_timeout: int = 0,
        site_device_id: str | None = None,
    ) -> None:
        """Initialize the client coordinator.

        Args:
            hass: Home Assistant instance
            api_client: Omada API client
            site_id: Site ID for the clients
            site_name: Human-readable site name
            selected_client_macs: List of MAC addresses to track
            scan_interval: Update interval in seconds
            disconnect_timeout: Grace period in minutes before marking client
                as disconnected after it disappears from the API (0 = immediate)
            site_device_id: Device-registry id of this site's own device,
                used as the via_device_id fallback for a client whose
                parent AP/switch/gateway isn't identified.

        """
        super().__init__(
            hass,
            _LOGGER,
            name=f"Omada Clients ({site_name})",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api_client = api_client
        self.site_id = site_id
        self.site_name = site_name
        self.selected_client_macs = set(selected_client_macs)
        self.disconnect_timeout = disconnect_timeout  # minutes
        self.site_device_id = site_device_id

        # Last-seen timestamps for each tracked client (used for grace period).
        # Public so device_tracker.py can read without pylint protected-access.
        self.last_seen: dict[str, dt.datetime] = {}
        # True once the full client list (scope 0) has been read.
        self._history_read = False

        # Normalized MACs of the site's blocked known clients on the last poll,
        # read only on controllers with the v1 clients endpoint. None when the
        # list was not read; block switches then keep the block they remember.
        self.blocked_macs: set[str] | None = None

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch client data from API.

        Returns:
            Dictionary mapping client MAC addresses to client data

        """
        _LOGGER.debug(
            "Fetching client data for site %s (tracking %d clients)",
            self.site_id,
            len(self.selected_client_macs),
        )

        try:
            if not self._history_read:
                # First refresh: scope 0 lists every known client once, so
                # offline and blocked tracked clients start with their data.
                all_clients = await self.api_client.get_all_clients(
                    self.site_id, scope=0, page_size=1000
                )
                self._history_read = True
            else:
                # Later polls skip the site's client history (scope 0 took
                # 17 s a page on 14,042 known clients, GH #263): online (1)
                # plus blocked (3), so a blocked client stays controllable.
                all_clients = await self.api_client.get_all_clients(
                    self.site_id, scope=1, page_size=1000
                ) + await self.api_client.get_all_clients(
                    self.site_id, scope=3, page_size=1000
                )

            # Filter to only the selected clients and index by MAC
            clients_by_mac: dict[str, Any] = {}
            now = dt_util.utcnow()
            for client in all_clients:
                mac = client.get("mac")
                if mac and mac in self.selected_client_macs:
                    processed = process_client(client)
                    clients_by_mac[mac] = processed
                    # Stamp last_seen for active clients
                    if processed.get("active"):
                        self.last_seen[mac] = now

            # A tracked client in neither list went offline and is not
            # blocked (scope 3 is authoritative): keep its last known data.
            # Not on v1, which lists online clients only; there the block
            # switch decides from the known-clients list or its memory.
            if not self.api_client.uses_v1_clients:
                for mac, last in (self.data or {}).items():
                    if mac not in clients_by_mac and mac in self.selected_client_macs:
                        clients_by_mac[mac] = {
                            **last,
                            "active": False,
                            "blocked": False,
                        }

            _LOGGER.debug(
                "Fetched %d/%d selected clients from site %s",
                len(clients_by_mac),
                len(self.selected_client_macs),
                self.site_id,
            )
        except Exception as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err

        if self.api_client.uses_v1_clients:
            await self._merge_blocked_clients(clients_by_mac)
        return clients_by_mac

    async def _merge_blocked_clients(self, clients_by_mac: dict[str, Any]) -> None:
        """Keep tracked blocked clients that the v1 client list hides.

        The v1 clients endpoint lists online clients only, without their block
        state, so a blocked client drops out of the data. The site's known
        clients carry a ``block`` field for online and offline clients; their
        blocked rows keep each tracked blocked client in the data (blocked,
        inactive), so its switch stays available and can unblock it. A failure
        here is not fatal: the client list is still returned.
        """
        try:
            known = await self.api_client.get_known_clients(self.site_id)
        except (OmadaApiError, TimeoutError) as err:
            _LOGGER.debug(
                "Could not fetch known clients for site %s: %s", self.site_id, err
            )
            self.blocked_macs = None
            return

        blocked = {
            normalize_client_mac(row["mac"]): row
            for row in known
            if row.get("block") is True and row.get("mac")
        }
        self.blocked_macs = set(blocked)

        for mac in self.selected_client_macs:
            row = blocked.get(normalize_client_mac(mac))
            if row is None:
                continue
            if mac in clients_by_mac:
                clients_by_mac[mac]["blocked"] = True
            else:
                clients_by_mac[mac] = process_client(
                    {**row, "mac": mac, "blocked": True, "active": False}
                )


class OmadaAppTrafficCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Coordinator for Omada application traffic data with daily reset."""

    def __init__(
        self,
        hass: HomeAssistant,
        api_client: OmadaApiClient,
        site_id: str,
        site_name: str,
        selected_client_macs: list[str],
        selected_app_ids: list[str],
        scan_interval: int = SCAN_INTERVAL,
    ) -> None:
        """Initialize the app traffic coordinator.

        Args:
            hass: Home Assistant instance
            api_client: Omada API client
            site_id: Site ID for the clients
            site_name: Human-readable site name
            selected_client_macs: List of client MAC addresses to track
            selected_app_ids: List of application IDs to track
            scan_interval: Update interval in seconds

        """
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_app_traffic_{site_id}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api_client = api_client
        self.site_id = site_id
        self.site_name = site_name
        self._partial_log = PartialFailureLog(site_name)
        self.selected_client_macs = selected_client_macs
        self.selected_app_ids = selected_app_ids
        self._last_reset: dt.datetime | None = None

    def _get_midnight_today(self) -> dt.datetime:
        """Get midnight of current day in HA timezone."""
        now = dt_util.now()
        midnight: dt.datetime = dt_util.start_of_local_day(now)
        return midnight

    def _should_reset(self) -> bool:
        """Check if data should be reset (new day)."""
        midnight_today = self._get_midnight_today()

        if self._last_reset is None:
            return True

        # Reset if we've crossed into a new day
        return self._last_reset < midnight_today

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        """Fetch application traffic data for all selected clients.

        Returns:
            Dictionary mapping client MAC -> app_id -> traffic data
            Format: {
                "AA:BB:CC:DD:EE:FF": {
                    "123": {"upload": 1024, "download": 2048, "app_name": "Netflix"},
                    "456": {"upload": 512, "download": 1024, "app_name": "YouTube"},
                },
            }

        """
        try:
            # Check if we should reset (new day)
            if self._should_reset():
                _LOGGER.debug(
                    "Resetting app traffic data for new day in site %s", self.site_name
                )
                self._last_reset = self._get_midnight_today()

            # Get time range: midnight today to now
            midnight = self._get_midnight_today()
            now = dt_util.now()
            start_timestamp = int(midnight.timestamp())
            end_timestamp = int(now.timestamp())

            # Fetch app traffic for each client
            client_app_data: dict[str, dict[str, Any]] = {}

            for client_mac in self.selected_client_macs:
                try:
                    # Get app traffic for this client
                    app_traffic_list = await self.api_client.get_client_app_traffic(
                        self.site_id,
                        client_mac,
                        start_timestamp,
                        end_timestamp,
                    )
                    self._partial_log.ok(f"app traffic for client {client_mac}")

                    # Process and filter to only selected apps
                    client_apps: dict[str, Any] = {}
                    for app_data in app_traffic_list:
                        app_id = str(app_data.get("applicationId", ""))

                        if app_id in self.selected_app_ids:
                            client_apps[app_id] = {
                                "upload": app_data.get("upload", 0),
                                "download": app_data.get("download", 0),
                                "traffic": app_data.get("traffic", 0),
                                "app_name": app_data.get("applicationName", "Unknown"),
                                "app_description": app_data.get(
                                    "applicationDescription"
                                ),
                                "family": app_data.get("familyName"),
                            }

                    if client_apps:
                        client_app_data[client_mac] = client_apps

                except OmadaApiError as err:
                    self._partial_log.failed(
                        f"app traffic for client {client_mac}",
                        "Failed to fetch app traffic for client %s: %s",
                        client_mac,
                        err,
                    )
                    # Continue with other clients even if one fails

            _LOGGER.debug(
                "Fetched app traffic for %d/%d clients in site %s",
                len(client_app_data),
                len(self.selected_client_macs),
                self.site_name,
            )

        except OmadaApiError as err:
            raise UpdateFailed(f"Error communicating with API: {err}") from err

        return client_app_data


class OmadaDeviceStatsCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Coordinator for historical device traffic statistics (daily totals)."""

    def __init__(
        self,
        hass: HomeAssistant,
        api_client: OmadaApiClient,
        site_coordinator: OmadaSiteCoordinator,
        scan_interval: int = DEFAULT_STATS_SCAN_INTERVAL,
    ) -> None:
        """Initialize the device stats coordinator.

        Args:
            hass: Home Assistant instance
            api_client: Omada API client
            site_coordinator: Site coordinator providing the device list
            scan_interval: Update interval in seconds

        """
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_device_stats_{site_coordinator.site_id}",
            update_interval=timedelta(seconds=scan_interval),
        )
        self.api_client = api_client
        self.site_coordinator = site_coordinator

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        """Fetch daily traffic statistics for all devices.

        Uses the hourly stats endpoint to sum traffic from midnight to now.
        The daily endpoint only returns complete-day buckets and yields no
        data for the current (incomplete) day.

        Returns:
            Dictionary mapping device MAC -> {"daily_tx": int, "daily_rx": int}

        """
        devices = (
            self.site_coordinator.data.get("devices", {})
            if self.site_coordinator.data
            else {}
        )
        if not devices:
            return {}

        # Time range: midnight today (local) to now.
        now = dt_util.now()
        midnight = dt_util.start_of_local_day(now)
        start_ts = int(midnight.timestamp())
        end_ts = int(now.timestamp())

        site_id = self.site_coordinator.site_id
        stats: dict[str, dict[str, Any]] = {}

        for mac, device in devices.items():
            device_type = device.get("type", "").lower()
            if device_type not in ("gateway", "switch"):
                continue

            try:
                entries = await self.api_client.get_device_stats(
                    site_id=site_id,
                    device_mac=mac,
                    device_type=device_type,
                    interval="hourly",
                    start=start_ts,
                    end=end_ts,
                    attrs=["tx", "rx"],
                )
                # For switch and gateway the API returns OswStatDTO-style
                # entries where tx/rx are nested per-port inside a 'ports'
                # array rather than at the top level of each entry.  Fall
                # back to top-level tx/rx only when no ports array is present
                # (future-proofing for device types that use flat stats).
                total_tx = 0
                total_rx = 0
                for entry in entries:
                    ports = entry.get("ports")
                    if ports:
                        # Sum across all ports in this time-bucket.
                        total_tx += sum(p.get("tx", 0) for p in ports)
                        total_rx += sum(p.get("rx", 0) for p in ports)
                    else:
                        total_tx += entry.get("tx", 0)
                        total_rx += entry.get("rx", 0)
                stats[mac] = {
                    "daily_tx": total_tx,
                    "daily_rx": total_rx,
                }
            except OmadaApiError as err:
                _LOGGER.debug(
                    "Failed to fetch daily stats for %s %s: %s",
                    device_type,
                    mac,
                    err,
                )
                # Continue with other devices — partial failure is acceptable.

        _LOGGER.debug(
            "Fetched daily traffic stats for %d/%d devices in site %s",
            len(stats),
            len(devices),
            self.site_coordinator.site_name,
        )
        return stats


class OmadaThreatHeatmapCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator for a single site's threat heatmap rolling window."""

    def __init__(
        self,
        hass: HomeAssistant,
        api_client: OmadaApiClient,
        site_id: str,
        site_name: str,
        window: str,
        entry_site_id: str | None = None,
    ) -> None:
        """Initialize the threat heatmap coordinator.

        Args:
            hass: Home Assistant instance
            api_client: Omada API client
            site_id: Site ID to fetch threat data for
            site_name: Human-readable site name
            window: Rolling window name ("daily", "weekly", or "monthly")
            entry_site_id: Site ID for unique IDs and the site device, see
                OmadaSiteCoordinator (defaults to site_id)

        """
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_threat_heatmap_{window}_{site_id}",
            update_interval=timedelta(seconds=THREAT_HEATMAP_INTERVALS[window]),
        )
        self.api_client = api_client
        self.site_id = site_id
        self.entry_site_id = entry_site_id or site_id
        self.site_name = site_name
        self.window = window

    def _unavailable_data(self, window_start: int, window_end: int) -> dict[str, Any]:
        """Return an empty, marked-unavailable data dict for this window."""
        return {
            "source": THREAT_HEATMAP_SOURCE,
            "site_id": self.site_id,
            "site_name": self.site_name,
            "window": self.window,
            "window_start": window_start,
            "window_end": window_end,
            "total_rows": 0,
            "fetched_rows": 0,
            "skipped_rows": 0,
            "max": 0,
            "points": [],
            "available": False,
        }

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch and aggregate threat rows for this site's rolling window.

        An unsupported endpoint or transient API error marks the data
        unavailable (or keeps the last good data, if any) instead of
        failing the coordinator refresh — this is an optional, additive
        feature and must not block integration setup.

        Returns:
            Compact attribute dict matching the heatmap sensor contract

        """
        window_start, window_end = compute_window(self.window)

        try:
            rows = await self.api_client.get_threat_management(
                site_id=self.site_id,
                start_time=window_start,
                end_time=window_end,
            )
        except OmadaApiError as err:
            _LOGGER.debug(
                "Threat heatmap fetch failed for site %s (%s window): %s",
                self.site_name,
                self.window,
                err,
            )
            # self.data is None before the first successful update despite
            # being typed non-Optional (HA intentionally lies about this —
            # see DataUpdateCoordinator.__init__).
            if self.data is not None:
                return self.data
            return self._unavailable_data(  # type: ignore[unreachable]
                window_start, window_end
            )

        points, skipped_rows = aggregate_threat_points(rows)

        return {
            "source": THREAT_HEATMAP_SOURCE,
            "site_id": self.site_id,
            "site_name": self.site_name,
            "window": self.window,
            "window_start": window_start,
            "window_end": window_end,
            "total_rows": len(rows),
            "fetched_rows": len(rows),
            "skipped_rows": skipped_rows,
            "max": max((p["value"] for p in points), default=0),
            "points": points,
            "available": True,
        }
