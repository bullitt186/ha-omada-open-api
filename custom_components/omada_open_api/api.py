"""API client for Omada Open API."""

from __future__ import annotations

import datetime as dt
import logging
import time
from typing import TYPE_CHECKING, Any

import aiohttp

from .auth import ClientCredentialsAuth, OmadaAuthStrategy
from .const import (
    ACL_FALLBACK_MAX_PAGES,
    DEFAULT_TIMEOUT,
    VPN_REJECTED_RETRY_SECONDS,
    VPN_STATS_TYPES,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

_LOGGER = logging.getLogger(__name__)


class OmadaApiClient:
    """Omada Open API client."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token_update_callback: Callable[[str, str, str], Awaitable[None]],
        api_url: str,
        omada_id: str,
        client_id: str,
        client_secret: str,
        access_token: str,
        refresh_token: str,
        token_expires_at: dt.datetime,
        *,
        auth: OmadaAuthStrategy | None = None,
    ) -> None:
        """Initialize the API client.

        Args:
            session: aiohttp client session (injected from HA)
            token_update_callback: Async callback to persist updated tokens.
                Called with (access_token, refresh_token, expires_at_iso).
            api_url: Base API URL (cloud or local controller)
            omada_id: Omada controller ID
            client_id: OAuth2 client ID
            client_secret: OAuth2 client secret
            access_token: Current access token
            refresh_token: Current refresh token
            token_expires_at: When the access token expires
            auth: Optional pre-built auth strategy (overrides credential args)

        """
        self._session = session
        self._api_url = api_url.rstrip("/")
        self._omada_id = omada_id
        self._use_v1_clients = False
        # (url, vpnType or None) -> monotonic time the controller rejected it.
        self._vpn_rejected_at: dict[tuple[str, int | None], float] = {}

        if auth is not None:
            self._auth = auth
        else:
            self._auth = ClientCredentialsAuth(
                session=session,
                token_update_callback=token_update_callback,
                api_url=api_url,
                omada_id=omada_id,
                client_id=client_id,
                client_secret=client_secret,
                access_token=access_token,
                refresh_token=refresh_token,
                token_expires_at=token_expires_at,
            )

    @classmethod
    def from_auth(
        cls,
        session: aiohttp.ClientSession,
        auth: OmadaAuthStrategy,
        api_url: str,
        omada_id: str,
    ) -> OmadaApiClient:
        """Create a client that authenticates with a ready auth strategy.

        Args:
            session: aiohttp client session the requests use
            auth: Authentication strategy (OAuth or Fusion web session)
            api_url: Base API URL (cloud, local controller or Fusion gateway)
            omada_id: Omada controller ID

        """

        async def _unused_token_callback(*_args: str) -> None:
            """Token persistence is the auth strategy's own concern."""

        return cls(
            session=session,
            token_update_callback=_unused_token_callback,
            api_url=api_url,
            omada_id=omada_id,
            client_id="",
            client_secret="",
            access_token="",
            refresh_token="",
            token_expires_at=dt.datetime.now(dt.UTC),
            auth=auth,
        )

    @property
    def api_url(self) -> str:
        """Return the API URL."""
        return self._api_url

    @property
    def uses_v1_clients(self) -> bool:
        """Return True once the controller is read through the v1 clients endpoint.

        That endpoint lists online clients only, without their block state.
        """
        return self._use_v1_clients

    async def _authenticated_request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        expected_statuses: tuple[int, ...] = (),
    ) -> dict[str, Any]:
        """Make an authenticated API request with automatic token renewal.

        Handles HTTP 401 and API error codes -44112 (token expired), -44113
        (token invalid) and -1200 (logged out, how a Fusion gateway reports an
        ended web session) by refreshing the token and retrying once.

        Args:
            method: HTTP method ("get", "post", or "put")
            url: Full URL to request
            params: Query parameters
            json_data: JSON body (for POST requests)

        Returns:
            Parsed JSON response dictionary

        Raises:
            OmadaApiError: If the request fails after retry

        """
        await self._auth.ensure_valid_session()

        for attempt in range(2):
            headers: dict[str, str] = {"Content-Type": "application/json"}
            self._auth.decorate_request(headers)

            try:
                request_kwargs: dict[str, Any] = {
                    "headers": headers,
                    "timeout": aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT),
                }
                if params:
                    request_kwargs["params"] = params
                if json_data is not None:
                    request_kwargs["json"] = json_data

                async with getattr(self._session, method)(
                    url, **request_kwargs
                ) as response:
                    if response.status == 401:
                        if attempt == 0:
                            _LOGGER.debug(
                                "HTTP 401 on API request, refreshing token and "
                                "retrying (attempt %s)",
                                attempt + 1,
                            )
                            await self._auth.handle_auth_failure()
                            continue
                        response_text = await response.text()
                        raise OmadaApiError(
                            f"HTTP 401 after token refresh: {response_text}"
                        )

                    if response.status != 200:
                        response_text = await response.text()
                        # HTTP 404 means the endpoint is not supported.
                        if response.status in (404, *expected_statuses):
                            _LOGGER.debug(
                                "HTTP %s (expected): %s", response.status, url
                            )
                        else:
                            _LOGGER.error(
                                "HTTP error %s: %s", response.status, response_text
                            )
                        raise OmadaApiError(
                            f"HTTP {response.status}: {response_text}",
                            http_status=response.status,
                        )

                    result = await response.json(content_type=None)
                    error_code = result.get("errorCode")

                    # Token-related errors: refresh and retry
                    if error_code in (-44112, -44113, -1200):
                        if attempt == 0:
                            _LOGGER.info(
                                "API returned token error %s: %s, refreshing "
                                "token and retrying",
                                error_code,
                                result.get("msg", ""),
                            )
                            await self._auth.handle_auth_failure()
                            continue
                        raise OmadaApiError(
                            f"Token error {error_code} persists after refresh: "
                            f"{result.get('msg', '')}"
                        )

                    if error_code != 0:
                        error_msg = result.get("msg", "Unknown error")
                        raise OmadaApiError(
                            f"API error {error_code}: {error_msg}",
                            error_code=error_code,
                        )

                    return result  # type: ignore[no-any-return]

            except aiohttp.ClientError as err:
                raise OmadaApiError(f"Connection error: {err}") from err

        # Should not reach here, but just in case
        raise OmadaApiError("Request failed after all retry attempts")

    async def _get_all_pages(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        page_size: int = 100,
        expected_statuses: tuple[int, ...] = (),
    ) -> list[dict[str, Any]]:
        """Fetch every row of a paginated GET list endpoint.

        Args:
            url: Full URL of the list endpoint
            params: Extra query parameters sent with every page
            page_size: Rows requested per page (the Open API allows 1-1000)
            expected_statuses: HTTP statuses logged at debug level only

        Returns:
            Rows of all pages, in the order the controller returned them

        Raises:
            OmadaApiError: If a page request fails

        """

        async def fetch_page(page: int) -> dict[str, Any]:
            result = await self._authenticated_request(
                "get",
                url,
                params={"page": page, "pageSize": page_size, **(params or {})},
                expected_statuses=expected_statuses,
            )
            return result.get("result", {})  # type: ignore[no-any-return]

        return await self._collect_pages(fetch_page, page_size)

    @staticmethod
    async def _collect_pages(
        fetch_page: Callable[[int], Awaitable[dict[str, Any]]], page_size: int
    ) -> list[dict[str, Any]]:
        """Request pages from 1 on until totalRows rows are collected.

        Stops early when a page is shorter than ``page_size``, so a controller
        that over-reports totalRows cannot cause an endless loop.

        Args:
            fetch_page: Returns the ``result`` object (``data`` and
                ``totalRows``) of the given page number
            page_size: Rows requested per page

        Returns:
            Rows of all pages

        """
        rows: list[dict[str, Any]] = []
        page = 1
        while True:
            payload = await fetch_page(page)
            page_rows: list[dict[str, Any]] = payload.get("data", [])
            rows.extend(page_rows)
            if len(rows) >= payload.get("totalRows", 0) or len(page_rows) < page_size:
                return rows
            page += 1

    async def get_sites(self) -> list[dict[str, Any]]:
        """Get every site of the Omada controller, following all result pages.

        Returns:
            List of site dictionaries

        Raises:
            OmadaApiError: If API request fails

        """
        url = f"{self._api_url}/openapi/v1/{self._omada_id}/sites"
        return await self._get_all_pages(url)

    async def get_devices(self, site_id: str) -> list[dict[str, Any]]:
        """Fetch every device of a site, following all result pages.

        Args:
            site_id: The site ID to fetch devices for

        Returns:
            List of device dictionaries

        Raises:
            OmadaApiError: If fetching devices fails

        """
        url = f"{self._api_url}/openapi/v1/{self._omada_id}/sites/{site_id}/devices"
        _LOGGER.debug("Fetching devices from %s", url)
        return await self._get_all_pages(url)

    async def get_device_uplink_info(
        self, site_id: str, device_macs: list[str]
    ) -> list[dict[str, Any]]:
        """Get uplink information for specified devices.

        Args:
            site_id: Site ID
            device_macs: List of device MAC addresses to query

        Returns:
            List of uplink info dictionaries containing uplinkDeviceMac,
            uplinkDeviceName, uplinkDevicePort, linkSpeed, duplex

        Raises:
            OmadaApiError: If fetching uplink info fails

        """
        if not device_macs:
            return []

        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/devices/uplink-info"
        )

        _LOGGER.debug(
            "Fetching uplink info for %d devices from %s", len(device_macs), url
        )

        result = await self._authenticated_request(
            "post", url, json_data={"deviceMacs": device_macs}
        )
        return result["result"]  # type: ignore[no-any-return]

    async def get_clients(
        self, site_id: str, page: int = 1, page_size: int = 100, scope: int = 1
    ) -> dict[str, Any]:
        """Get clients for a site.

        Tries the v2 POST endpoint first. If the controller does not have it
        (errorCode -1600 on Fusion firmware, HTTP 404 on software controllers
        such as 5.15), falls back to the v1 GET endpoint permanently.

        Args:
            site_id: Site ID to get clients for
            page: Page number (starts at 1)
            page_size: Number of clients per page (1-1000)
            scope: Client scope filter — 0: all, 1: online (default),
                2: offline, 3: blocked

        Returns:
            Dictionary with client data including totalRows, currentPage,
            and data list

        """
        if self._use_v1_clients:
            if scope == 3:
                # The v1 endpoint lists online clients only, never blocked ones.
                return {"data": [], "totalRows": 0, "currentPage": page}
            return await self._get_clients_v1(site_id, page, page_size)

        try:
            url = f"{self._api_url}/openapi/v2/{self._omada_id}/sites/{site_id}/clients"
            body = {
                "page": page,
                "pageSize": page_size,
                "scope": scope,
                "filters": {},
            }
            result = await self._authenticated_request("post", url, json_data=body)
            return result["result"]  # type: ignore[no-any-return]
        except OmadaApiError as err:
            if err.error_code == -1600 or err.http_status == 404:
                _LOGGER.info("v2 clients endpoint unsupported, falling back to v1 GET")
                self._use_v1_clients = True
                return await self._get_clients_v1(site_id, page, page_size)
            raise

    async def _get_clients_v1(
        self, site_id: str, page: int = 1, page_size: int = 100
    ) -> dict[str, Any]:
        """Get clients using the v1 GET endpoint (Fusion fallback)."""
        url = f"{self._api_url}/openapi/v1/{self._omada_id}/sites/{site_id}/clients"
        params = {"page": page, "pageSize": page_size}
        result = await self._authenticated_request("get", url, params=params)
        return result["result"]  # type: ignore[no-any-return]

    async def get_all_clients(
        self, site_id: str, *, scope: int = 0, page_size: int = 200
    ) -> list[dict[str, Any]]:
        """Get every client of a site, following all result pages.

        Uses get_clients, so controllers without the v2 endpoint are read
        through the v1 GET endpoint, which lists online clients only.

        Args:
            site_id: Site ID to get clients for
            scope: Client scope filter — 0: all (default), 1: online,
                2: offline, 3: blocked
            page_size: Number of clients per page (1-1000)

        Returns:
            List of client dictionaries

        Raises:
            OmadaApiError: If a page request fails

        """

        async def fetch_page(page: int) -> dict[str, Any]:
            return await self.get_clients(
                site_id, page=page, page_size=page_size, scope=scope
            )

        try:
            return await self._collect_pages(fetch_page, page_size)
        except OmadaApiError as err:
            # Controller 6.4.0.57 rejects the full list with -1 "General error"
            # but serves the filtered lists (#305). Offline clients are left out.
            if scope != 0 or err.error_code != -1:
                raise
            _LOGGER.warning(
                "Controller cannot list all clients of site %s (%s); "
                "reading online and blocked clients instead",
                site_id,
                err,
            )
        return await self.get_all_clients(
            site_id, scope=1, page_size=page_size
        ) + await self.get_all_clients(site_id, scope=3, page_size=page_size)

    async def get_known_clients(
        self, site_id: str, page_size: int = 1000
    ) -> list[dict[str, Any]]:
        """Get every known client of a site, following all result pages.

        Uses "Get known clients list" (``insight/clients``), whose rows
        (``KnownClientVO``) include offline clients and carry ``mac``,
        ``name``, ``block`` and ``lastSeen``. The operation has no block
        filter, so callers pick blocked rows by their ``block`` field.

        Args:
            site_id: Site ID to get known clients for
            page_size: Number of clients per page (1-1000)

        Returns:
            List of known client rows

        Raises:
            OmadaApiError: If a page request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/insight/clients"
        )

        async def fetch_page(page: int) -> dict[str, Any]:
            params = {"page": page, "pageSize": page_size}
            result = await self._authenticated_request("get", url, params=params)
            return result["result"]  # type: ignore[no-any-return]

        return await self._collect_pages(fetch_page, page_size)

    async def get_applications(self, site_id: str) -> list[dict[str, Any]]:
        """Get every application available for DPI tracking in a site.

        Args:
            site_id: Site ID to get applications for

        Returns:
            List of application dictionaries with applicationId,
            application, description and family

        Raises:
            OmadaApiError: If a page request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/applicationControl/applications"
        )
        return await self._get_all_pages(url, page_size=1000)

    async def get_client_app_traffic(
        self, site_id: str, client_mac: str, start: int, end: int
    ) -> list[dict[str, Any]]:
        """Get application traffic data for a specific client.

        Args:
            site_id: Site ID
            client_mac: Client MAC address
            start: Start timestamp in seconds (Unix timestamp)
            end: End timestamp in seconds (Unix timestamp)

        Returns:
            List of application traffic data, each with:
            applicationId, applicationName, upload, download, traffic, etc.

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/dashboard/specificClientInfo/{client_mac}"
        )
        params = {"start": start, "end": end}

        result = await self._authenticated_request("get", url, params=params)
        return result.get("result", [])  # type: ignore[no-any-return]

    async def get_poe_usage(self, site_id: str) -> list[dict[str, Any]]:
        """Get PoE usage summary for all switches in a site.

        Fetches per-switch PoE budget data including total power,
        power used, and percentage used.

        Args:
            site_id: Site ID to get PoE usage for

        Returns:
            List of switch PoE usage dictionaries, each containing mac,
            name, portNum, totalPowerUsed, totalPercentUsed, totalPower,
            and poePorts breakdown.

        Raises:
            OmadaApiError: If fetching PoE usage data fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/dashboard/poe-usage"
        )

        _LOGGER.debug("Fetching PoE usage from %s", url)

        result = await self._authenticated_request("get", url)
        return result.get("result", [])  # type: ignore[no-any-return]

    async def get_switch_ports_poe(self, site_id: str) -> list[dict[str, Any]]:
        """Get PoE information for all switch ports in a site.

        Fetches all pages of PoE port data in a single loop.

        Args:
            site_id: Site ID to get PoE port data for

        Returns:
            List of PoE port dictionaries, each containing port, switchMac,
            switchName, portName, supportPoe, poe, power, voltage, current,
            poeStatus, pdClass, poeDisplayType, connectedStatus, etc.

        Raises:
            OmadaApiError: If fetching PoE data fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/switches/ports/poe-info"
        )
        all_ports = await self._get_all_pages(url, page_size=1000)
        _LOGGER.debug(
            "Fetched %d PoE port records for site %s", len(all_ports), site_id
        )
        return all_ports

    async def get_device_client_stats(
        self,
        site_id: str,
        device_macs: list[str],
    ) -> list[dict[str, Any]]:
        """Get per-band client counts for devices.

        Uses the global client stat endpoint to fetch per-radio client
        counts (2.4 GHz, 5 GHz, 5 GHz-2, 6 GHz) for up to 1000 devices
        in a single batch call.

        Args:
            site_id: Site ID the devices belong to
            device_macs: List of device MAC addresses to query

        Returns:
            List of dicts, each with mac, clientNum, clientNum2g,
            clientNum5g, clientNum5g2, clientNum6g

        Raises:
            OmadaApiError: If fetching client stats fails

        """
        if not device_macs:
            return []

        url = f"{self._api_url}/openapi/v1/{self._omada_id}/clients/stat/devices"
        devices = [{"mac": mac, "siteId": site_id} for mac in device_macs]

        _LOGGER.debug("Fetching per-band client stats for %d devices", len(device_macs))

        result = await self._authenticated_request(
            "post", url, json_data={"devices": devices}
        )
        return result.get("result", [])  # type: ignore[no-any-return]

    async def set_port_profile_override(
        self,
        site_id: str,
        switch_mac: str,
        port: int,
        *,
        enable: bool,
    ) -> None:
        """Enable or disable profile override for a switch port.

        Uses the multi-ports batch endpoint because the single-port
        endpoint returns error -1 on many controller firmware versions.

        Profile override must be enabled before changing PoE mode.

        Args:
            site_id: Site ID the switch belongs to
            switch_mac: MAC address of the switch (AA-BB-CC-DD-EE-FF format)
            port: Port number
            enable: Whether to enable profile override

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/switches/{switch_mac}"
            f"/multi-ports/profile-override"
        )
        _LOGGER.debug(
            "Setting profile override for %s port %d to %s",
            switch_mac,
            port,
            enable,
        )
        await self._authenticated_request(
            "put",
            url,
            json_data={
                "portList": [port],
                "profileOverrideEnable": enable,
            },
        )

    async def set_port_poe_mode(
        self,
        site_id: str,
        switch_mac: str,
        port: int,
        *,
        poe_enabled: bool,
    ) -> None:
        """Set PoE mode for a switch port.

        Uses the multi-ports batch endpoint because the single-port
        endpoint returns error -1 on many controller firmware versions.

        Profile override must be enabled first via set_port_profile_override.

        Args:
            site_id: Site ID the switch belongs to
            switch_mac: MAC address of the switch (AA-BB-CC-DD-EE-FF format)
            port: Port number
            poe_enabled: True for PoE on (802.3at/af), False for off

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/switches/{switch_mac}"
            f"/multi-ports/poe-mode"
        )
        poe_mode = 1 if poe_enabled else 0
        _LOGGER.debug(
            "Setting PoE mode for %s port %d to %d", switch_mac, port, poe_mode
        )
        await self._authenticated_request(
            "put",
            url,
            json_data={"portList": [port], "poeMode": poe_mode},
        )

    async def set_port_poe_via_port_patch(
        self,
        site_id: str,
        switch_mac: str,
        port: int,
        *,
        poe_enabled: bool,
    ) -> None:
        """Set PoE for a switch port by patching the port object.

        Fallback for controllers that reject the multi-ports and single-port
        poe-mode and profile-override endpoints with -1001. Observed on
        Software Controller 6.2.14.11 with a JetStream SG2428LP v1.0 and, per
        issue #81, on Agile Series switches. The port PATCH takes the profile
        override and the PoE mode in a single call.

        The controller merges most of this PATCH: a port field the body does
        not carry keeps its current value. The port name is the exception.
        Controller software 6.3.0.111 validates name on every PATCH of a port
        and does not merge it from the stored object, so a body without it is
        rejected with errorCode -39855, "The length of the port or LAG name is
        invalid.", whatever the PoE value is. The body therefore carries the
        PoE mode, the two fields the controller rejects the request without -
        profileId and operation - and the name, and every one of them is read
        back from the controller instead of being reconstructed. The name is
        sent only when the controller reported one, so a controller that never
        exposes it is unaffected. VLAN, speed, duplex and the remaining port
        settings are never sent.

        Args:
            site_id: Site ID the switch belongs to
            switch_mac: MAC address of the switch (AA-BB-CC-DD-EE-FF format)
            port: Port number
            poe_enabled: True for PoE on, False for off

        Raises:
            OmadaApiError: If the request fails or the port cannot be read

        """
        base = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/switches/{switch_mac}"
        )
        detail = await self._authenticated_request("get", base)
        ports = detail.get("result", {}).get("portList", [])
        port_data = next((p for p in ports if p.get("port") == port), None)
        if port_data is None or not port_data.get("profileId"):
            raise OmadaApiError(
                f"Port {port} profile not readable on switch {switch_mac}"
            )

        # The PATCH is rejected without an operation mode, and the switch
        # detail does not carry it; the PoE port list does.
        poe_rows = await self.get_switch_ports_poe(site_id)
        operation = next(
            (
                row.get("operation")
                for row in poe_rows
                if row.get("switchMac") == switch_mac and row.get("port") == port
            ),
            None,
        )
        if not operation:
            raise OmadaApiError(
                f"Port {port} operation mode not readable on switch {switch_mac}"
            )

        json_data: dict[str, Any] = {
            "profileId": port_data["profileId"],
            "profileOverrideEnable": True,
            "operation": operation,
            "poe": 1 if poe_enabled else 0,
        }

        # Controller 6.3.0.111 validates the port name on every PATCH and does
        # not merge it from the stored object, so send back the name the
        # controller reported. Never reconstruct one: a guessed name would
        # rename the port.
        port_name = port_data.get("name")
        if port_name:
            json_data["name"] = port_name

        _LOGGER.debug(
            "Patching port object for %s port %d, PoE %s",
            switch_mac,
            port,
            "on" if poe_enabled else "off",
        )
        await self._authenticated_request(
            "patch",
            f"{base}/ports/{port}",
            json_data=json_data,
        )

    async def reboot_device(self, site_id: str, device_mac: str) -> None:
        """Reboot a device (AP, switch, or gateway).

        Args:
            site_id: Site ID the device belongs to
            device_mac: MAC address of the device (AA-BB-CC-DD-EE-FF format)

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/devices/{device_mac}/reboot"
        )
        _LOGGER.debug("Rebooting device %s", device_mac)
        await self._authenticated_request("post", url)

    async def reconnect_client(self, site_id: str, client_mac: str) -> None:
        """Reconnect a wireless client.

        Args:
            site_id: Site ID the client belongs to
            client_mac: MAC address of the client

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/clients/{client_mac}/reconnect"
        )
        _LOGGER.debug("Reconnecting client %s", client_mac)
        await self._authenticated_request("post", url)

    async def start_wlan_optimization(self, site_id: str, *, strategy: int = 0) -> None:
        """Start WLAN/RF optimization for a site.

        Args:
            site_id: Site ID to optimize
            strategy: 0 = Global Optimization, 1 = Optimization Adjustment

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/cmd/rfPlanning/rrmOptimization"
        )
        _LOGGER.debug(
            "Starting WLAN optimization for site %s (strategy=%d)", site_id, strategy
        )
        await self._authenticated_request(
            "post", url, json_data={"optimizationStrategy": strategy}
        )

    async def block_client(self, site_id: str, client_mac: str) -> None:
        """Block a client from the network.

        Args:
            site_id: Site ID the client belongs to
            client_mac: MAC address of the client

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/clients/{client_mac}/block"
        )
        _LOGGER.debug("Blocking client %s", client_mac)
        await self._authenticated_request("post", url)

    async def unblock_client(self, site_id: str, client_mac: str) -> None:
        """Unblock a client from the network.

        Args:
            site_id: Site ID the client belongs to
            client_mac: MAC address of the client

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/clients/{client_mac}/unblock"
        )
        _LOGGER.debug("Unblocking client %s", client_mac)
        await self._authenticated_request("post", url)

    async def rename_client(self, site_id: str, client_mac: str, name: str) -> None:
        """Set the name of a client on the controller.

        Args:
            site_id: Site ID the client belongs to
            client_mac: MAC address of the client
            name: New client name

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/clients/{client_mac}/name"
        )
        _LOGGER.debug("Renaming client %s", client_mac)
        await self._authenticated_request("patch", url, json_data={"name": name})

    async def get_firmware_info(self, site_id: str, device_mac: str) -> dict[str, Any]:
        """Get latest firmware information for a device.

        Args:
            site_id: Site ID containing the device
            device_mac: MAC address of the device

        Returns:
            Dictionary with curFwVer, lastFwVer, fwReleaseLog

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/devices/{device_mac}/latest-firmware-info"
        )
        _LOGGER.debug("Fetching firmware info for %s", device_mac)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def start_online_upgrade(
        self, site_id: str, device_mac: str
    ) -> dict[str, Any]:
        """Start online firmware upgrade for a device.

        Args:
            site_id: Site ID containing the device
            device_mac: MAC address of the device

        Returns:
            API response

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/devices/{device_mac}/start-online-upgrade"
        )
        _LOGGER.debug("Starting online upgrade for %s", device_mac)
        result = await self._authenticated_request("post", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def get_led_setting(self, site_id: str) -> dict[str, Any]:
        """Get LED setting for a site.

        Args:
            site_id: Site ID

        Returns:
            Dictionary with 'enable' boolean

        Raises:
            OmadaApiError: If the request fails

        """
        url = f"{self._api_url}/openapi/v1/{self._omada_id}/sites/{site_id}/led"
        _LOGGER.debug("Fetching LED setting for site %s", site_id)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def set_led_setting(self, site_id: str, *, enable: bool) -> dict[str, Any]:
        """Set LED setting for a site.

        Args:
            site_id: Site ID
            enable: Whether to enable LEDs

        Returns:
            API response

        Raises:
            OmadaApiError: If the request fails

        """
        url = f"{self._api_url}/openapi/v1/{self._omada_id}/sites/{site_id}/led"
        _LOGGER.debug("Setting LED %s for site %s", "on" if enable else "off", site_id)
        result = await self._authenticated_request(
            "put", url, json_data={"enable": enable}
        )
        return result.get("result", {})  # type: ignore[no-any-return]

    async def get_ap_led_setting(self, site_id: str, ap_mac: str) -> dict[str, Any]:
        """Get LED setting for a specific AP.

        Args:
            site_id: Site ID
            ap_mac: AP MAC address

        Returns:
            AP general config payload containing ledSetting

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/aps/{ap_mac}/general-config"
        )
        _LOGGER.debug("Fetching AP LED setting for %s in site %s", ap_mac, site_id)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def set_ap_led_setting(
        self, site_id: str, ap_mac: str, *, led_setting: int
    ) -> dict[str, Any]:
        """Set LED setting for a specific AP.

        Args:
            site_id: Site ID
            ap_mac: AP MAC address
            led_setting: 0=off, 1=on, 2=follow site setting

        Returns:
            API response payload

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/aps/{ap_mac}/general-config"
        )
        _LOGGER.debug(
            "Setting AP LED mode %s for %s in site %s",
            led_setting,
            ap_mac,
            site_id,
        )
        result = await self._authenticated_request(
            "patch",
            url,
            json_data={"ledSetting": led_setting},
        )
        return result.get("result", {})  # type: ignore[no-any-return]

    async def check_write_access(self, site_id: str) -> bool:
        """Check if the API credentials have write access to a site.

        Performs a non-destructive probe by reading the current LED setting
        and writing the same value back. If the write succeeds the credentials
        have editing rights; a permissions error means viewer-only access.

        Args:
            site_id: Site ID to test against

        Returns:
            True if write access is available, False otherwise.

        """
        try:
            current = await self.get_led_setting(site_id)
            led_enabled = current.get("enable", True)
            await self.set_led_setting(site_id, enable=led_enabled)
        except OmadaApiError as err:
            if err.error_code in (-1005, -1007):
                _LOGGER.info(
                    "API credentials have viewer-only access to site %s "
                    "(write probe returned error %s). "
                    "PoE and LED switches will not be created",
                    site_id,
                    err.error_code,
                )
                return False
            # Unexpected error — log but assume write access to avoid
            # hiding entities unnecessarily.
            _LOGGER.warning(
                "Unexpected error during write-access probe for site %s: %s",
                site_id,
                err,
            )
            return True
        except Exception:
            _LOGGER.debug(
                "Write-access probe failed for site %s, assuming write access",
                site_id,
                exc_info=True,
            )
            return True
        _LOGGER.debug("Write-access probe succeeded for site %s", site_id)
        return True

    async def locate_device(
        self, site_id: str, device_mac: str, *, enable: bool
    ) -> None:
        """Enable or disable the locate function on a device.

        Args:
            site_id: Site ID containing the device
            device_mac: MAC address of the device
            enable: True to start locating, False to stop

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/devices/{device_mac}/locate"
        )
        _LOGGER.debug(
            "%s locate for %s",
            "Enabling" if enable else "Disabling",
            device_mac,
        )
        await self._authenticated_request(
            "post", url, json_data={"locateEnable": enable}
        )

    async def get_ap_radios(self, site_id: str, ap_mac: str) -> dict[str, Any]:
        """Get radio information for an AP.

        Args:
            site_id: Site ID containing the AP
            ap_mac: MAC address of the AP

        Returns:
            Dictionary with radio traffic and channel info per band

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/aps/{ap_mac}/radios"
        )
        _LOGGER.debug("Fetching radio info for AP %s", ap_mac)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def get_gateway_info(self, site_id: str, gateway_mac: str) -> dict[str, Any]:
        """Get gateway information including temperature.

        Args:
            site_id: Site ID containing the gateway
            gateway_mac: MAC address of the gateway

        Returns:
            Dictionary with gateway info including temp field

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/gateways/{gateway_mac}"
        )
        _LOGGER.debug("Fetching gateway info for %s", gateway_mac)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def get_site_ssids(self, site_id: str) -> list[dict[str, Any]]:
        """Get all SSIDs for a site.

        Args:
            site_id: Site ID

        Returns:
            List of SSID configurations (flattened from all WLANs)

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/wireless-network/ssids?type=3"
        )
        _LOGGER.debug("Fetching SSIDs for site %s (type=3: all device types)", site_id)
        result = await self._authenticated_request("get", url)

        # Response structure: {"errorCode": 0, "result": [{"wlanId": "...", "ssidList": [...]}]}
        wlans = result.get("result", [])

        # Log detailed WLAN information for debugging
        _LOGGER.debug("Raw SSID API response: %d WLANs returned", len(wlans))
        for i, wlan in enumerate(wlans):
            wlan_name = wlan.get("wlanName", "Unknown")
            ssid_count = len(wlan.get("ssidList", []))
            ssid_names = [s.get("ssidName", "?") for s in wlan.get("ssidList", [])]
            _LOGGER.debug(
                "  WLAN %d: '%s' - %d SSIDs: %s",
                i + 1,
                wlan_name,
                ssid_count,
                ssid_names,
            )

        # Flatten all SSIDs from all WLANs into a single list
        all_ssids: list[dict[str, Any]] = []
        for wlan in wlans:
            ssid_list = wlan.get("ssidList", [])
            # Add wlanId and wlanName to each SSID for context
            for ssid in ssid_list:
                ssid_with_wlan = ssid.copy()
                ssid_with_wlan["wlanId"] = wlan.get("wlanId")
                ssid_with_wlan["wlanName"] = wlan.get("wlanName")
                all_ssids.append(ssid_with_wlan)

        _LOGGER.debug(
            "Fetched %d SSIDs across %d WLANs for site %s",
            len(all_ssids),
            len(wlans),
            site_id,
        )
        return all_ssids

    async def get_site_ssids_comprehensive(self, site_id: str) -> list[dict[str, Any]]:
        """Get all SSIDs for a site by iterating through all WLAN groups.

        This method uses the more comprehensive approach:
        1. Get all WLAN groups for the site
        2. For each WLAN group, get all SSIDs (with pagination)

        This returns ALL SSIDs regardless of MAC authentication configuration,
        unlike get_site_ssids which may filter SSIDs.

        Args:
            site_id: Site ID

        Returns:
            List of SSID configurations (flattened from all WLANs)

        Raises:
            OmadaApiError: If the request fails

        """
        # Step 1: Get all WLAN groups
        wlans_url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/wireless-network/wlans"
        )
        _LOGGER.debug("Fetching WLAN groups for site %s", site_id)
        wlans_result = await self._authenticated_request("get", wlans_url)
        wlan_groups = wlans_result.get("result", [])
        _LOGGER.debug("Found %d WLAN groups for site %s", len(wlan_groups), site_id)

        # Step 2: Get SSIDs for each WLAN group
        all_ssids: list[dict[str, Any]] = []
        for wlan in wlan_groups:
            wlan_id = wlan.get("wlanId")
            wlan_name = wlan.get("name", "Unknown")
            if not wlan_id:
                continue

            # Fetch SSIDs for this WLAN group with pagination
            ssids_url = (
                f"{self._api_url}/openapi/v1/{self._omada_id}"
                f"/sites/{site_id}/wireless-network/wlans/{wlan_id}/ssids"
            )

            wlan_ssids: list[dict[str, Any]] = []
            for ssid in await self._get_all_pages(ssids_url):
                # Add wlanId and wlanName to each SSID, and normalize field names
                ssid_with_wlan = ssid.copy()
                ssid_with_wlan["wlanId"] = wlan_id
                ssid_with_wlan["wlanName"] = wlan_name
                # Normalize field names: this endpoint uses "name"/"ssidId"
                # but we want consistent "ssidName"/"ssidId" everywhere
                if "name" in ssid_with_wlan and "ssidName" not in ssid_with_wlan:
                    ssid_with_wlan["ssidName"] = ssid_with_wlan["name"]
                wlan_ssids.append(ssid_with_wlan)

            ssid_names = [s.get("ssidName", s.get("name", "?")) for s in wlan_ssids]
            _LOGGER.debug(
                "WLAN '%s': fetched %d SSIDs: %s",
                wlan_name,
                len(wlan_ssids),
                ssid_names,
            )
            all_ssids.extend(wlan_ssids)

        _LOGGER.debug(
            "Fetched %d total SSIDs across %d WLAN groups for site %s",
            len(all_ssids),
            len(wlan_groups),
            site_id,
        )
        return all_ssids

    async def update_ssid_basic_config(
        self,
        site_id: str,
        wlan_id: str,
        ssid_id: str,
        config: dict[str, Any],
    ) -> None:
        """Update SSID basic configuration.

        Args:
            site_id: Site ID
            wlan_id: WLAN group ID
            ssid_id: SSID ID
            config: Configuration dictionary (name, band, broadcast, etc.)

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/wireless-network/wlans/{wlan_id}"
            f"/ssids/{ssid_id}/update-basic-config"
        )
        _LOGGER.debug("Updating SSID %s basic config in site %s", ssid_id, site_id)
        await self._authenticated_request("patch", url, json_data=config)

    async def get_ssid_detail(
        self, site_id: str, wlan_id: str, ssid_id: str
    ) -> dict[str, Any]:
        """Get detailed SSID information.

        Args:
            site_id: Site ID
            wlan_id: WLAN group ID
            ssid_id: SSID ID

        Returns:
            Dictionary with SSID details

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/wireless-network/wlans/{wlan_id}"
            f"/ssids/{ssid_id}"
        )
        _LOGGER.debug("Fetching SSID %s detail from site %s", ssid_id, site_id)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def get_ap_ssid_overrides(self, site_id: str, ap_mac: str) -> dict[str, Any]:
        """Get AP SSID override configuration.

        Args:
            site_id: Site ID
            ap_mac: AP MAC address (format: AA-BB-CC-DD-EE-FF)

        Returns:
            Dictionary with SSID override configuration:
            {
                "ssidOverrides": [
                    {
                        "ssidId": "...",
                        "ssidEntryId": 123,
                        "ssidName": "...",
                        "ssidEnable": true,
                        "band": [0, 1],
                        "security": 3,
                        ...
                    }
                ]
            }

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v2/{self._omada_id}"
            f"/sites/{site_id}/aps/{ap_mac}/override"
        )
        _LOGGER.debug("Fetching SSID overrides for AP %s in site %s", ap_mac, site_id)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def update_ap_ssid_override(
        self,
        site_id: str,
        ap_mac: str,
        ssid_entry_id: int,
        ssid_name: str,
        ssid_enable: bool,
    ) -> None:
        """Enable/disable SSID on a specific AP.

        This method fetches the current override configuration, modifies the
        specified SSID, and sends back the complete list. The API requires
        sending all SSIDs in the override list, not just the one being changed.

        Args:
            site_id: Site ID
            ap_mac: AP MAC address (format: AA-BB-CC-DD-EE-FF)
            ssid_entry_id: SSID entry ID from get_ap_ssid_overrides
            ssid_name: SSID name (for logging only, not modified in API)
            ssid_enable: True to enable, False to disable

        Raises:
            OmadaApiError: If the request fails

        """
        # First, get current override configuration
        current_config = await self.get_ap_ssid_overrides(site_id, ap_mac)
        ssid_overrides = current_config.get("ssidOverrides", [])

        # Build the PATCH payload with the required fields per schema
        # SsidOverrideOpenApiV2VO requires: ssidEntryId, overrideSsidEnable, overrideVlanEnable
        # Plus ssidEnable to actually control whether the SSID is enabled on this AP
        patch_overrides = []
        for override in ssid_overrides:
            ssid_entry = override.get("ssidEntryId")

            # Build override entry with required fields
            # Keep overrideSsidEnable and overrideVlanEnable at their current values
            patch_entry = {
                "ssidEntryId": ssid_entry,
                "overrideSsidEnable": override.get("overrideSsidEnable", False),
                "overrideVlanEnable": override.get("overrideVlanEnable", False),
            }

            # If this is the SSID we're modifying, set ssidEnable to control enable/disable
            if ssid_entry == ssid_entry_id:
                patch_entry["ssidEnable"] = ssid_enable
            # Preserve existing ssidEnable state for other SSIDs
            elif override.get("ssidEnable") is not None:
                patch_entry["ssidEnable"] = override["ssidEnable"]

            patch_overrides.append(patch_entry)

        # Send the complete list back to the API
        url = (
            f"{self._api_url}/openapi/v2/{self._omada_id}"
            f"/sites/{site_id}/aps/{ap_mac}/override"
        )

        payload = {"ssidOverrides": patch_overrides}

        _LOGGER.debug(
            "Updating SSID override for AP %s in site %s: entry_id=%d, name=%s, enable=%s (total overrides: %d)",
            ap_mac,
            site_id,
            ssid_entry_id,
            ssid_name,
            ssid_enable,
            len(patch_overrides),
        )
        await self._authenticated_request("patch", url, json_data=payload)

    async def get_gateway_wan_status(
        self, site_id: str, gateway_mac: str
    ) -> list[dict[str, Any]]:
        """Get WAN port status for a gateway including live traffic rates.

        Args:
            site_id: Site ID containing the gateway
            gateway_mac: MAC address of the gateway

        Returns:
            List of WAN port status dictionaries with traffic rates,
            latency, packet loss, and connection status.
            Only ports in WAN mode (mode == 0) are returned.

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/gateways/{gateway_mac}/wan-status"
        )
        _LOGGER.debug("Fetching WAN status for gateway %s", gateway_mac)
        result = await self._authenticated_request("get", url)
        wan_ports: list[dict[str, Any]] = result.get("result", [])
        # Filter to only WAN-mode ports (mode == 0)
        return [p for p in wan_ports if p.get("mode") == 0]

    async def get_device_stats(
        self,
        site_id: str,
        device_mac: str,
        device_type: str,
        interval: str,
        start: int,
        end: int,
        attrs: list[str],
    ) -> list[dict[str, Any]]:
        """Get device statistics for a given time range.

        Args:
            site_id: Site ID containing the device
            device_mac: MAC address of the device
            device_type: Device type ("ap", "gateway", "switch")
            interval: Time interval ("5min", "hourly", "daily")
            start: Start timestamp (Unix epoch seconds)
            end: End timestamp (Unix epoch seconds)
            attrs: List of attributes to query (e.g. ["tx", "rx"])

        Returns:
            List of stat entries, each a dict with requested attrs and a timestamp.

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v2/{self._omada_id}"
            f"/sites/{site_id}/stat/{device_mac}/{interval}"
        )
        params = {"type": device_type}
        json_data = {
            "start": start,
            "end": end,
            "attrs": attrs,
        }
        _LOGGER.debug(
            "Fetching %s stats for %s %s (attrs: %s)",
            interval,
            device_type,
            device_mac,
            attrs,
        )
        result = await self._authenticated_request(
            "post", url, params=params, json_data=json_data
        )
        raw = result.get("result", [])
        if isinstance(raw, list):
            return raw
        # Single object returned — wrap in a list for consistency.
        return [raw]

    async def get_ap_radio_config(self, site_id: str, ap_mac: str) -> dict[str, Any]:
        """Get radio configuration for an AP.

        Args:
            site_id: Site ID containing the AP
            ap_mac: MAC address of the AP

        Returns:
            Dictionary with radioSetting2g/5g/5g1/5g2/6g keys, each containing
            radioEnable and other radio configuration fields.

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/aps/{ap_mac}/radio-config"
        )
        _LOGGER.debug("Fetching radio config for AP %s", ap_mac)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def set_ap_radio_enabled(
        self, site_id: str, ap_mac: str, *, band: str, enabled: bool
    ) -> None:
        """Enable or disable a radio band on an AP.

        Args:
            site_id: Site ID containing the AP
            ap_mac: MAC address of the AP
            band: Band identifier ("2g", "5g", "5g1", "5g2", "6g")
            enabled: True to enable the radio, False to disable

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/aps/{ap_mac}/radio-config"
        )
        band_key = f"radioSetting{band}"
        payload = {band_key: {"radioEnable": enabled}}
        _LOGGER.debug(
            "%s radio band %s on AP %s",
            "Enabling" if enabled else "Disabling",
            band,
            ap_mac,
        )
        await self._authenticated_request("patch", url, json_data=payload)

    async def get_wlan_optimization_status(self, site_id: str) -> dict[str, Any]:
        """Get WLAN/RF planning optimization status for a site.

        Args:
            site_id: Site ID to query

        Returns:
            Dictionary with status (0-3), beforeIndex, afterIndex fields.
            status: 0=completed/applied, 1=no result, 2=running, 3=canceling

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/rfPlanning/result"
        )
        _LOGGER.debug("Fetching WLAN optimization status for site %s", site_id)
        result = await self._authenticated_request("get", url)
        return result.get("result", {})  # type: ignore[no-any-return]

    async def get_switch_port_details(
        self,
        site_id: str,
    ) -> list[dict[str, Any]]:
        """Get switch port details — confirms which MACs have wired ports.

        Returns an empty list if the endpoint is unavailable or returns an error,
        making the caller resilient to missing data.

        Args:
            site_id: Site ID to query

        Returns:
            List of switch port detail dicts, each containing at least a 'mac' field.

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/switches/ports/switch-detail"
        )
        try:
            result = await self._authenticated_request("get", url)
        except OmadaApiError:
            return []
        raw = result.get("result", {})
        # API may return a list directly or wrapped in data.
        if isinstance(raw, list):
            return raw
        return raw.get("data", [])  # type: ignore[no-any-return]

    async def get_threat_management(
        self,
        *,
        site_id: str,
        start_time: int,
        end_time: int,
        archived: bool = False,
        page_size: int = 100,
    ) -> list[dict[str, Any]]:
        """Fetch threat-management rows for a site within a time window.

        Fetches all pages until every row has been retrieved. Callers are
        responsible for treating ``OmadaApiError`` (e.g. HTTP 404 on
        controllers that don't support this endpoint) as unavailable data
        rather than an integration setup failure.

        Args:
            site_id: Site ID to query
            start_time: Window start, Unix timestamp in seconds
            end_time: Window end, Unix timestamp in seconds
            archived: False for active threat rows (default)
            page_size: Rows per page (1-1000)

        Returns:
            List of raw threat-management row dictionaries

        Raises:
            OmadaApiError: If the request fails

        """
        url = f"{self._api_url}/openapi/v1/{self._omada_id}/security/threat-management"
        params: dict[str, Any] = {
            "siteList": site_id,
            "archived": str(archived).lower(),
            "filters.startTime": start_time,
            "filters.endTime": end_time,
            "sorts.time": "desc",
        }
        all_rows = await self._get_all_pages(url, params, page_size=page_size)
        _LOGGER.debug(
            "Fetched %d threat-management rows for site %s", len(all_rows), site_id
        )
        return all_rows

    async def get_gateway_wan_speed_test_result(
        self, site_id: str, gateway_mac: str
    ) -> dict[str, Any]:
        """Get the latest WAN speed-test result for a gateway.

        Args:
            site_id: The site identifier.
            gateway_mac: The gateway MAC address.

        Returns:
            The unwrapped speed-test result payload.

        Raises:
            OmadaApiError: If the request fails.

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/gateways/{gateway_mac}/speedTestResult"
        )
        result = await self._authenticated_request("get", url)
        speed_test_result: dict[str, Any] = result.get("result", {})
        return speed_test_result

    async def get_gateway_wan_speed_test_ports(
        self, site_id: str, gateway_mac: str
    ) -> list[dict[str, Any]]:
        """Get Fusion WAN ports, including the UUID used to start a test."""
        url = (
            f"{self._api_url}/openapi/v2/{self._omada_id}"
            f"/sites/{site_id}/dashboard/gateway/isp/load"
        )
        try:
            result = await self._authenticated_request("get", url)
        except OmadaApiError as err:
            # A standard (non-Fusion) controller doesn't expose this ISP
            # dashboard endpoint at all. Degrade to "no Fusion ports" so
            # the speed-test coordinator can still return the working v1
            # speedTestResult data instead of failing every cycle. See
            # GH #68. Some controllers reject the path with errorCode -1600
            # ("Unsupported request path") instead of HTTP 404. See GH #64.
            if err.http_status == 404 or err.error_code == -1600:
                return []
            raise
        gateways: list[dict[str, Any]] = result.get("result", {}).get("data", [])
        for gateway in gateways:
            if gateway.get("mac") != gateway_mac:
                continue
            ports = gateway.get("ispInfo", {}).get("ispArr", [])
            if not isinstance(ports, list):
                return []
            return [port for port in ports if isinstance(port, dict)]
        return []

    async def get_gateway_wan_speed_test_history(
        self, site_id: str, gateway_mac: str, port_uuid: str
    ) -> dict[str, Any] | None:
        """Get the most recent completed speed test for one Fusion WAN port."""
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/gateways/{gateway_mac}/speedTestResult/dateList"
        )
        result = await self._authenticated_request(
            "post",
            url,
            json_data={
                "portUuid": port_uuid,
                "currentPage": 1,
                "currentPageSize": 1,
            },
        )
        rows: list[dict[str, Any]] = result.get("result", {}).get("data", [])
        return rows[0] if rows else None

    async def trigger_gateway_wan_speed_test(
        self, site_id: str, gateway_mac: str, port_uuids: list[str]
    ) -> None:
        """Start a WAN speed test for selected gateway ports.

        Args:
            site_id: The site identifier.
            gateway_mac: The gateway MAC address.
            port_uuids: WAN port UUIDs to include in the test.

        Raises:
            OmadaApiError: If the request fails.

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/gateways/{gateway_mac}/speedTest"
        )
        await self._authenticated_request(
            "post", url, json_data={"portUuidList": port_uuids}
        )

    async def _get_vpn_stats(self, url: str, vpn_kind: str) -> list[dict[str, Any]]:
        """Fetch VPN stats, querying each vpnType if the controller needs one.

        Some controllers reject the unfiltered call and require
        filters.vpnType, either with errorCode -1001 or a bare Tomcat HTTP
        400 (GH #67). Each type is then queried and the rows merged. A
        rejected request is skipped until VPN_REJECTED_RETRY_SECONDS pass.

        Raises:
            OmadaApiError: With http_status 400 if every request is rejected,
                or on any other request failure.

        """
        rows: list[dict[str, Any]] = []
        accepted = False
        for vpn_type in (None, *VPN_STATS_TYPES[vpn_kind]):
            key = (url, vpn_type)
            rejected_at = self._vpn_rejected_at.get(key)
            if (
                rejected_at is not None
                and time.monotonic() - rejected_at < VPN_REJECTED_RETRY_SECONDS
            ):
                continue
            filters = None if vpn_type is None else {"filters.vpnType": vpn_type}
            try:
                type_rows = await self._get_all_pages(
                    url, filters, expected_statuses=(400,)
                )
            except OmadaApiError as err:
                if err.error_code != -1001 and err.http_status != 400:
                    raise
                _LOGGER.debug("VPN stats request rejected (vpnType %s)", vpn_type)
                self._vpn_rejected_at[key] = time.monotonic()
                continue
            self._vpn_rejected_at.pop(key, None)
            if vpn_type is None:
                return type_rows
            rows.extend(type_rows)
            accepted = True
        if not accepted:
            raise OmadaApiError(
                "Controller rejected every VPN stats request", http_status=400
            )
        return rows

    async def get_vpn_s2s_stats(self, site_id: str) -> list[dict[str, Any]]:
        """Get site-to-site VPN tunnel status list.

        Args:
            site_id: Site ID to query

        Returns:
            List of S2S VPN tunnel status dictionaries.

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/setting/vpn/stats/s2s"
        )
        _LOGGER.debug("Fetching S2S VPN stats for site %s", site_id)
        return await self._get_vpn_stats(url, "s2s")

    async def get_vpn_server_stats(self, site_id: str) -> list[dict[str, Any]]:
        """Get VPN server status list.

        Args:
            site_id: Site ID to query

        Returns:
            List of VPN server status dictionaries.

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/setting/vpn/stats/server"
        )
        _LOGGER.debug("Fetching VPN server stats for site %s", site_id)
        return await self._get_vpn_stats(url, "server")

    async def get_vpn_client_stats(self, site_id: str) -> list[dict[str, Any]]:
        """Get VPN client status list.

        Args:
            site_id: Site ID to query

        Returns:
            List of VPN client status dictionaries.

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/setting/vpn/stats/client"
        )
        _LOGGER.debug("Fetching VPN client stats for site %s", site_id)
        return await self._get_vpn_stats(url, "client")

    def _gateway_acl_base_url(self, site_id: str) -> str:
        """Return the ACL base URL for a site."""
        return f"{self._api_url}/openapi/v1/{self._omada_id}/sites/{site_id}/acls"

    async def get_gateway_acl_config_mode(self, site_id: str) -> int:
        """Get the gateway ACL config mode of a site.

        Args:
            site_id: Site ID to query

        Returns:
            0 when rules are built through profiles (``osg-acls``), 1 when
            custom rules are used (``osg-custom-acls``). Controllers that do
            not expose the endpoint are treated as profile mode (0).

        """
        url = f"{self._gateway_acl_base_url(site_id)}/osg-config-mode"
        try:
            result = await self._authenticated_request("get", url)
        except OmadaApiError as err:
            _LOGGER.debug(
                "Gateway ACL config mode unavailable for site %s (%s); "
                "assuming profile mode",
                site_id,
                err,
            )
            return 0
        return int(result.get("result", {}).get("mode", 0))

    async def _get_gateway_acl_rows(
        self, site_id: str, mode: int
    ) -> list[dict[str, Any]]:
        """Fetch the gateway ACL rules for the given config mode."""
        base = self._gateway_acl_base_url(site_id)
        endpoint = "osg-custom-acls" if mode == 1 else "osg-acls"
        return await self._get_acl_rows(f"{base}/{endpoint}")

    async def _get_acl_rows(self, url: str) -> list[dict[str, Any]]:
        """Fetch every rule from an ACL list endpoint, skipping unreadable ones.

        Some controllers answer a page with ``-1 General error`` when it
        contains a rule they cannot serialise, which would make the whole
        list unreadable. In that case the rules are read one per page and the
        unreadable ones are skipped.
        """
        try:
            return await self._get_all_pages(url)
        except OmadaApiError as err:
            if err.error_code != -1:
                raise
            _LOGGER.debug("ACL list %s failed (%s); reading rule by rule", url, err)
        return await self._get_acl_rows_one_by_one(url)

    async def _get_acl_rows_one_by_one(self, url: str) -> list[dict[str, Any]]:
        """Read an ACL list with one rule per page and skip unreadable rules."""
        rows: list[dict[str, Any]] = []
        total: int | None = None
        skipped = 0
        last_error: OmadaApiError | None = None
        page = 1
        while page <= (total if total is not None else ACL_FALLBACK_MAX_PAGES):
            try:
                result = await self._authenticated_request(
                    "get", url, params={"page": page, "pageSize": 1}
                )
            except OmadaApiError as err:
                if err.error_code != -1:
                    raise
                last_error = err
                skipped += 1
            else:
                payload = result.get("result", {})
                total = payload.get("totalRows", 0)
                rows.extend(payload.get("data", []))
            page += 1
        if total is None and last_error is not None:
            raise last_error
        if skipped:
            _LOGGER.debug("Skipped %s ACL rule(s) the controller cannot read", skipped)
        return rows

    async def get_gateway_acls(self, site_id: str) -> list[dict[str, Any]]:
        """Get all gateway ACL rules of a site (profile or custom mode).

        Args:
            site_id: Site ID to query

        Returns:
            List of rule dictionaries with at least ``id``, ``name`` and
            ``status`` (all pages).

        Raises:
            OmadaApiError: If the request fails

        """
        _LOGGER.debug("Fetching gateway ACLs for site %s", site_id)
        mode = await self.get_gateway_acl_config_mode(site_id)
        _LOGGER.debug("Gateway ACL config mode for site %s: %s", site_id, mode)
        return await self._get_gateway_acl_rows(site_id, mode)

    async def set_gateway_acl_status(
        self, site_id: str, acl_id: str, *, enabled: bool
    ) -> None:
        """Enable or disable a gateway ACL rule.

        The rule is read fresh (not from cached coordinator data) so edits
        made in the controller UI since the last poll are not overwritten.
        Profile mode PUTs the editable rule fields with only ``status`` changed;
        custom mode uses the batch-edit endpoint, keeping the log status.

        Args:
            site_id: Site ID the rule belongs to
            acl_id: ID of the gateway ACL rule
            enabled: Whether the rule should be enabled

        Raises:
            OmadaApiError: If the rule no longer exists or a request fails

        """
        mode = await self.get_gateway_acl_config_mode(site_id)
        rules = await self._get_gateway_acl_rows(site_id, mode)
        rule = next((r for r in rules if r.get("id") == acl_id), None)
        if rule is None:
            msg = f"Gateway ACL {acl_id} not found in site {site_id}"
            raise OmadaApiError(msg)
        _LOGGER.debug(
            "Setting gateway ACL %s to %s in site %s (mode %s)",
            acl_id,
            "enabled" if enabled else "disabled",
            site_id,
            mode,
        )
        base = self._gateway_acl_base_url(site_id)
        if mode == 1:
            await self._authenticated_request(
                "post",
                f"{base}/gateway-acls/batch-edit",
                json_data={
                    "ids": [acl_id],
                    "selectType": "include",
                    "status": int(enabled),
                    "log": int(bool(rule.get("logStatus"))),
                },
            )
            return
        await self._authenticated_request(
            "put",
            f"{base}/osg-acls/{acl_id}",
            # id and index are read-only and not part of the modify model.
            json_data={
                key: value for key, value in rule.items() if key not in ("id", "index")
            }
            | {"status": enabled},
        )

    async def get_vpn_s2s_peers(
        self, site_id: str, tunnel_id: str
    ) -> list[dict[str, Any]]:
        """Get per-peer stats for an S2S VPN tunnel.

        Args:
            site_id: Site ID to query
            tunnel_id: Numeric tunnel ID from the S2S stats response

        Returns:
            List of peer status dictionaries.

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/setting/vpn/stats/s2s/{tunnel_id}/peer"
        )
        _LOGGER.debug("Fetching S2S VPN peers for tunnel %s", tunnel_id)
        return await self._get_all_pages(url)

    async def get_vpn_server_clients(
        self, site_id: str, tunnel_id: str
    ) -> list[dict[str, Any]]:
        """Get per-client stats for a VPN server tunnel.

        Args:
            site_id: Site ID to query
            tunnel_id: Numeric tunnel ID from the VPN server stats response

        Returns:
            List of client status dictionaries.

        Raises:
            OmadaApiError: If the request fails

        """
        url = (
            f"{self._api_url}/openapi/v1/{self._omada_id}"
            f"/sites/{site_id}/setting/vpn/stats/server/{tunnel_id}/client"
        )
        _LOGGER.debug("Querying VPN server clients for tunnel %s", tunnel_id)
        return await self._get_all_pages(url)

    @property
    def auth(self) -> OmadaAuthStrategy:
        """Return the auth strategy."""
        return self._auth

    @property
    def session(self) -> aiohttp.ClientSession:
        """Return the underlying aiohttp session (carries the Fusion cookie jar)."""
        return self._session


async def async_get_controller_id(session: aiohttp.ClientSession, api_url: str) -> str:
    """Read the Omada controller ID from the unauthenticated info endpoint.

    Fusion gateways and local controllers report their ID as ``omadacId`` in
    the result of ``GET /api/info``.

    Args:
        session: aiohttp client session to use
        api_url: Base URL of the controller or gateway

    Returns:
        The controller ID

    Raises:
        OmadaApiError: If the endpoint cannot be reached, returns an error,
            or reports no controller ID

    """
    url = f"{api_url.rstrip('/')}/api/info"
    try:
        async with session.get(
            url, timeout=aiohttp.ClientTimeout(total=DEFAULT_TIMEOUT)
        ) as response:
            if response.status != 200:
                raise OmadaApiError(
                    f"Controller info endpoint returned HTTP {response.status}",
                    http_status=response.status,
                )
            result = await response.json(content_type=None)
    except aiohttp.ClientError as err:
        raise OmadaApiError(f"Connection error: {err}") from err

    error_code = result.get("errorCode")
    if error_code != 0:
        raise OmadaApiError(
            f"Controller info error: {result.get('msg', 'Unknown')}",
            error_code=error_code,
        )
    omada_cid = (result.get("result") or {}).get("omadacId")
    if not omada_cid:
        raise OmadaApiError("Could not detect Omada Controller ID")
    return omada_cid  # type: ignore[no-any-return]


class OmadaApiError(Exception):
    """General API exception."""

    def __init__(
        self,
        message: str,
        error_code: int | None = None,
        http_status: int | None = None,
    ) -> None:
        """Initialize with optional error code and HTTP status."""
        super().__init__(message)
        self.error_code = error_code
        self.http_status = http_status


class OmadaApiAuthError(OmadaApiError):
    """Authentication exception."""
