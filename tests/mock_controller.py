"""A stand-in for an Omada controller: the local Open API over plain HTTP.

``python -m tests.mock_controller`` starts it on its own;
``python -m tests.run_home_assistant`` starts it together with Home Assistant.

Only for development. The payloads are the samples the tests already use; paths,
request bodies and error codes come from ``api.py`` and ``auth.py``. What neither
of them settles is marked "Assumption" below. State lives in memory: a write
shows in later reads, a restart resets it.

Requests the mock does not know are answered with errorCode -1600, as
controllers do (GH #64), and logged as UNKNOWN. ``POST /mock/fail`` makes chosen
requests fail, see ``MockController.add_failure``.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
import logging
import re
import secrets
import time
from typing import Any

from aiohttp import web

from .conftest import (
    SAMPLE_CLIENT_WIRED,
    SAMPLE_CLIENT_WIRELESS,
    SAMPLE_DEVICE_AP,
    SAMPLE_DEVICE_GATEWAY,
    SAMPLE_DEVICE_STATS_HOURLY,
    SAMPLE_DEVICE_SWITCH,
    SAMPLE_POE_PORT_ACTIVE,
    SAMPLE_POE_PORT_INACTIVE,
    SAMPLE_POE_USAGE,
    SAMPLE_UPLINK_INFO,
    SAMPLE_WAN_PORT_1,
    SAMPLE_WAN_PORT_2,
    TEST_ACCESS_TOKEN,
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_OMADA_ID,
    TEST_REFRESH_TOKEN,
    TEST_SITE_ID,
    TEST_SITE_NAME,
)
from .test_coordinator_radio_util import SAMPLE_RADIO_RESPONSE
from .test_coordinator_threat_heatmap import ROW_US
from .test_coordinator_vpn import (
    SAMPLE_VPN_CLIENT,
    SAMPLE_VPN_S2S_TUNNEL,
    SAMPLE_VPN_SERVER,
)
from .test_switch_ap_radio import SAMPLE_RADIO_CONFIG_DUAL
from .test_switch_ap_ssid import SAMPLE_AP_SSID_OVERRIDE
from .test_switch_gateway_acl import RULE_OFF, RULE_ON

_LOGGER = logging.getLogger(__name__)

Json = dict[str, Any]
Handler = Callable[[web.Request, Json], Any]

# Assumption: how long an optimization runs. Longer than one device poll, so
# Home Assistant sees the running state.
OPTIMIZATION_SECONDS = 90
# What controller 6.4.0.53 (RC) answers to a form-encoded refresh (GH #292).
FORM_UNSUPPORTED_MSG = (
    "Invalid request parameters. Content-Type "
    "'application/x-www-form-urlencoded;charset=UTF-8' is not supported; "
    "supported: application/json, application/yaml, application/*+json; "
    "send no request body if the endpoint does not need one."
)
WLAN_ID = "wlan_001"
SITE = f"sites/{TEST_SITE_ID}"
AP, SWITCH, GATEWAY = (
    device["mac"]
    for device in (SAMPLE_DEVICE_AP, SAMPLE_DEVICE_SWITCH, SAMPLE_DEVICE_GATEWAY)
)
WAN_PORT = {"port": 1, "portUuid": "1_opaque-port-id", "name": "WAN1"}


class ControllerError(Exception):
    """An error the controller reports as errorCode with HTTP 200."""

    def __init__(self, code: int, msg: str) -> None:
        super().__init__(msg)
        self.code = code


def _find(rows: list[Json], **match: Any) -> Json:
    """Return the first row with the given values."""
    for row in rows:
        if all(row.get(key) == value for key, value in match.items()):
            return row
    raise LookupError(match)


def _page(rows: list[Json], params: Any) -> Json:
    """Return one page the way every list endpoint wraps it."""
    page, size = int(params.get("page", 1)), int(params.get("pageSize", 100))
    data = rows[(page - 1) * size : page * size]
    return {"totalRows": len(rows), "currentPage": page, "data": data}


class MockController:
    """State and request handlers of the mock."""

    def __init__(self, refresh_body: str = "form") -> None:
        # The body the refresh_token grant takes: "form" (GH #63), "json"
        # (GH #292) or "none", which refuses both.
        self.refresh_body = refresh_body
        # (grant type, Content-Type) of every token request.
        self.token_requests: list[tuple[str, str]] = []
        self.unknown_requests: list[str] = []
        self.failures: list[Json] = []
        self._tokens = {TEST_ACCESS_TOKEN}
        self._refresh_tokens = {TEST_REFRESH_TOKEN}
        self._optimizing_until = 0.0

        self.devices: list[Json] = deepcopy(
            [SAMPLE_DEVICE_AP, SAMPLE_DEVICE_SWITCH, SAMPLE_DEVICE_GATEWAY]
        )
        for device in self.devices:
            # The samples carry 14; binary_sensor.py reads 1 as online.
            device["status"] = 1
        self.clients: list[Json] = deepcopy(
            [SAMPLE_CLIENT_WIRELESS, SAMPLE_CLIENT_WIRED]
        )
        # The switch detail carries profileId and name, the PoE list carries
        # operation (test_api_poe_port_patch.py); one row serves both here.
        self.ports: list[Json] = [
            {
                **port,
                "name": port["portName"],
                "profileId": "profile_all",
                "profileOverrideEnable": False,
                "operation": "switching",
            }
            for port in (SAMPLE_POE_PORT_ACTIVE, SAMPLE_POE_PORT_INACTIVE)
        ]
        # Fields from the SSID detail in test_switch_ssid.py.
        self.ssids: list[Json] = [
            {
                "ssidId": SAMPLE_AP_SSID_OVERRIDE["ssidId"],
                "name": SAMPLE_AP_SSID_OVERRIDE["ssidName"],
                "broadcast": True,
                "band": 7,
                "vlanEnable": False,
                "vlanSetting": {"mode": 0},
                "enable11r": False,
                "guestNetEnable": False,
                "mloEnable": False,
            }
        ]
        self.ssid_overrides: list[Json] = [deepcopy(SAMPLE_AP_SSID_OVERRIDE)]
        self.radio_config: Json = deepcopy(SAMPLE_RADIO_CONFIG_DUAL)
        self.acls: list[Json] = deepcopy([RULE_ON, RULE_OFF])
        self.site_led: Json = {"enable": True}
        self.ap_config: Json = {"ledSetting": 2}
        # Values of test_api_wan_speed.py and test_sensor_wan_speed.py.
        self.speed_test: Json = {
            "portId": 1,
            "portName": "WAN1",
            "down": 987_000_000,
            "up": 123_000_000,
            "latency": 7,
            "time": 1_787_226_476,
            "status": 1,
        }

    def app(self) -> web.Application:
        """Return the web application with every known route."""
        app = web.Application(middlewares=[self._middleware])
        app.router.add_post("/mock/fail", self._post_failure)
        app.router.add_delete("/mock/fail", self._delete_failures)
        app.router.add_get(
            "/api/info", self._endpoint(lambda _r, _b: {"omadacId": TEST_OMADA_ID})
        )
        app.router.add_post("/openapi/authorize/token", self._token)
        for route, handler in self._routes().items():
            method, version, path = re.split("[ /]", route, maxsplit=2)
            app.router.add_route(
                method,
                f"/openapi/{version}/{TEST_OMADA_ID}/{path}",
                self._endpoint(handler, needs_token=True),
            )
        app.router.add_route("*", "/{path:.*}", self._unknown)
        return app

    def _routes(self) -> dict[str, Handler]:
        """Return the handler of every authenticated "METHOD version/path"."""

        def rows(data: list[Json]) -> Handler:
            return lambda request, _body: _page(data, request.query)

        def fixed(data: Any) -> Handler:
            return lambda _request, _body: data

        def merge(data: Json) -> Handler:
            return lambda _request, body: data.update(body)

        ssids = f"{SITE}/wireless-network/wlans/{WLAN_ID}/ssids"
        ports = f"{SITE}/switches/{SWITCH}"
        gateway = f"{SITE}/gateways/{GATEWAY}"
        vpn = f"{SITE}/setting/vpn/stats"
        return {
            "GET v1/sites": rows([{"siteId": TEST_SITE_ID, "name": TEST_SITE_NAME}]),
            # Devices
            f"GET v1/{SITE}/devices": rows(self.devices),
            f"POST v1/{SITE}/devices/uplink-info": self._uplink_info,
            "POST v1/clients/stat/devices": self._client_stats,
            f"GET v1/{SITE}/devices/{{mac}}/latest-firmware-info": self._firmware,
            f"POST v1/{SITE}/devices/{{mac}}/start-online-upgrade": self._upgrade,
            f"POST v1/{SITE}/devices/{{mac}}/reboot": self._reboot,
            f"POST v1/{SITE}/devices/{{mac}}/locate": self._locate,
            f"POST v2/{SITE}/stat/{{mac}}/hourly": self._device_stats,
            f"GET v1/{SITE}/led": fixed(self.site_led),
            f"PUT v1/{SITE}/led": merge(self.site_led),
            # Access point and WLANs
            f"GET v1/{SITE}/aps/{AP}/general-config": fixed(self.ap_config),
            f"PATCH v1/{SITE}/aps/{AP}/general-config": merge(self.ap_config),
            f"GET v1/{SITE}/aps/{AP}/radios": fixed(SAMPLE_RADIO_RESPONSE),
            f"GET v1/{SITE}/aps/{AP}/radio-config": fixed(self.radio_config),
            f"PATCH v1/{SITE}/aps/{AP}/radio-config": self._set_radio,
            f"GET v2/{SITE}/aps/{AP}/override": fixed(
                {"ssidOverrides": self.ssid_overrides}
            ),
            f"PATCH v2/{SITE}/aps/{AP}/override": self._set_ssid_overrides,
            f"GET v1/{SITE}/wireless-network/wlans": fixed(
                [{"wlanId": WLAN_ID, "name": "Default"}]
            ),
            f"GET v1/{ssids}": rows(self.ssids),
            f"GET v1/{ssids}/{{id}}": self._ssid,
            f"PATCH v1/{ssids}/{{id}}/update-basic-config": (
                lambda request, body: self._ssid(request, body).update(body)
            ),
            f"GET v1/{SITE}/radio-frequency-planning/result": self._optimization,
            f"POST v1/{SITE}/cmd/rfPlanning/rrmOptimization": self._optimize,
            # Switch
            f"GET v1/{SITE}/dashboard/poe-usage": fixed([SAMPLE_POE_USAGE]),
            f"GET v1/{SITE}/switches/ports/poe-info": rows(self.ports),
            f"GET v1/{SITE}/switches/ports/switch-detail": fixed([{"mac": SWITCH}]),
            f"GET v1/{ports}": fixed({"mac": SWITCH, "portList": self.ports}),
            f"PUT v1/{ports}/multi-ports/profile-override": self._set_port_override,
            f"PUT v1/{ports}/multi-ports/poe-mode": self._set_poe_mode,
            f"PATCH v1/{ports}/ports/{{port}}": self._patch_port,
            # Gateway. The temperature is an invented value.
            f"GET v1/{gateway}": fixed({"temp": 45}),
            f"GET v1/{gateway}/wan-status": fixed(
                [SAMPLE_WAN_PORT_1, SAMPLE_WAN_PORT_2]
            ),
            f"GET v2/{SITE}/dashboard/gateway/isp/load": fixed(
                {"data": [{"mac": GATEWAY, "ispInfo": {"ispArr": [WAN_PORT]}}]}
            ),
            f"GET v1/{gateway}/speedTestResult": fixed(
                {"status": 0, "portSpeedResults": []}
            ),
            f"POST v1/{gateway}/speedTestResult/dateList": fixed(
                {"data": [self.speed_test]}
            ),
            f"POST v1/{gateway}/speedTest": self._start_speed_test,
            f"GET v1/{vpn}/s2s": rows([SAMPLE_VPN_S2S_TUNNEL]),
            f"GET v1/{vpn}/server": rows([SAMPLE_VPN_SERVER]),
            f"GET v1/{vpn}/client": rows([SAMPLE_VPN_CLIENT]),
            f"GET v1/{vpn}/s2s/{{id}}/peer": rows([]),
            f"GET v1/{vpn}/server/{{id}}/client": rows([]),
            "GET v1/security/threat-management": rows([ROW_US]),
            f"GET v1/{SITE}/acls/osg-config-mode": fixed({"mode": 0}),
            f"GET v1/{SITE}/acls/osg-acls": rows(self.acls),
            f"PUT v1/{SITE}/acls/osg-acls/{{id}}": (
                lambda request, body: _find(
                    self.acls, id=request.match_info["id"]
                ).update(body)
            ),
            # Clients
            f"POST v2/{SITE}/clients": self._clients,
            f"GET v1/{SITE}/clients": self._clients_v1,
            f"GET v1/{SITE}/insight/clients": self._known_clients,
            f"POST v1/{SITE}/clients/{{mac}}/{{action}}": self._client_action,
            f"PATCH v1/{SITE}/clients/{{mac}}/name": self._rename_client,
        }

    # --- Plumbing ----------------------------------------------------------

    @web.middleware
    async def _middleware(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        """Log every request and apply the failures asked for."""
        line = f"{request.method} {request.path}"
        _LOGGER.info("%s", line)
        if not request.path.startswith("/mock/"):
            for failure in self.failures:
                if not re.search(failure["path"], line):
                    continue
                _LOGGER.info("FAILING %s: %s", line, failure)
                await asyncio.sleep(failure.get("delay", 0))
                if "status" in failure:
                    return web.Response(status=failure["status"], text="Mock failure")
                if "error_code" in failure:
                    return self._error(failure["error_code"], "Mock failure")
                break
        return await handler(request)

    def add_failure(self, failure: Json) -> None:
        """Make matching requests fail until the failures are cleared.

        Keys: ``path``, a regular expression searched in "METHOD /path", and at
        least one of ``error_code`` (errorCode with HTTP 200), ``status`` (HTTP
        status) and ``delay`` (seconds before the answer; the integration gives
        up after DEFAULT_TIMEOUT, 30 seconds).
        """
        kinds = failure.keys() - {"path"}
        if "path" not in failure or not kinds:
            raise ValueError("Needs path and one of error_code, status, delay")
        if unknown := kinds - {"error_code", "status", "delay"}:
            raise ValueError(f"Unknown keys: {sorted(unknown)}")
        re.compile(failure["path"])
        self.failures.append(failure)

    async def _post_failure(self, request: web.Request) -> web.Response:
        try:
            self.add_failure(await request.json())
        except (ValueError, re.error) as err:
            return web.json_response({"error": str(err)}, status=400)
        return web.json_response(self.failures)

    async def _delete_failures(self, _request: web.Request) -> web.Response:
        self.failures.clear()
        return web.json_response(self.failures)

    @staticmethod
    def _error(code: int, msg: str) -> web.Response:
        return web.json_response({"errorCode": code, "msg": msg})

    def _endpoint(
        self, handler: Handler, *, needs_token: bool = False
    ) -> Callable[[web.Request], Awaitable[web.Response]]:
        """Wrap a handler in the token check and the controller's envelope."""

        async def endpoint(request: web.Request) -> web.Response:
            token = request.headers.get("Authorization", "")
            if needs_token and token.removeprefix("AccessToken=") not in self._tokens:
                return self._error(-44113, "The access token is invalid.")
            try:
                body = await request.json() if request.can_read_body else {}
                result = handler(request, body)
            except ControllerError as err:
                return self._error(err.code, str(err))
            except (LookupError, TypeError, ValueError) as err:
                # Assumption: also the answer for an unknown device or client.
                _LOGGER.warning("REJECTED %s: %r", request.path, err)
                return self._error(-1001, "Invalid request parameters.")
            return web.json_response(
                {"errorCode": 0, "msg": "Success.", "result": result}
            )

        return endpoint

    async def _unknown(self, request: web.Request) -> web.Response:
        line = f"{request.method} {request.path_qs}"
        _LOGGER.warning("UNKNOWN %s", line)
        self.unknown_requests.append(line)
        return self._error(-1600, "Unsupported request path.")

    async def _token(self, request: web.Request) -> web.Response:
        """Issue tokens for both grants auth.py uses."""
        grant_type = request.query.get("grant_type", "")
        self.token_requests.append((grant_type, request.content_type))
        if grant_type == "refresh_token":
            data: Any
            if request.content_type == "application/json":
                # Controllers of the "form" kind reject a JSON body (GH #63).
                data = await request.json() if self.refresh_body == "json" else {}
            elif self.refresh_body == "form":
                data = await request.post()
            else:
                return self._error(-1001, FORM_UNSUPPORTED_MSG)
            if "refresh_token" not in data:
                return self._error(-1001, "Invalid request parameters.")
            if data["refresh_token"] not in self._refresh_tokens:
                return self._error(-44114, "Refresh token expired")
        else:
            data = await request.json()
        if (data.get("client_id"), data.get("client_secret")) != (
            TEST_CLIENT_ID,
            TEST_CLIENT_SECRET,
        ):
            return self._error(-44106, "Invalid client credentials")
        access, refresh = secrets.token_hex(), secrets.token_hex()
        self._tokens.add(access)
        self._refresh_tokens.add(refresh)
        result = {
            "accessToken": access,
            "tokenType": "bearer",
            "expiresIn": 7200,
            "refreshToken": refresh,
        }
        return web.json_response({"errorCode": 0, "msg": "Success.", "result": result})

    # --- Devices -----------------------------------------------------------

    def _device(self, request: web.Request) -> Json:
        return _find(self.devices, mac=request.match_info["mac"])

    def _uplink_info(self, _request: web.Request, body: Json) -> list[Json]:
        return [
            row for row in SAMPLE_UPLINK_INFO if row["deviceMac"] in body["deviceMacs"]
        ]

    def _client_stats(self, _request: web.Request, body: Json) -> list[Json]:
        stats = []
        for device in body["devices"]:
            channels = [
                client["channel"]
                for client in self.clients
                if client["active"] and client.get("apMac") == device["mac"]
            ]
            low = sum(channel <= 14 for channel in channels)
            stats.append(
                {
                    "mac": device["mac"],
                    "clientNum": len(channels),
                    "clientNum2g": low,
                    "clientNum5g": len(channels) - low,
                }
            )
        return stats

    def _firmware(self, request: web.Request, _body: Json) -> Json:
        """Offer an update for the access point only (invented version)."""
        device = self._device(request)
        current = device["firmwareVersion"]
        return {
            "curFwVer": current,
            "lastFwVer": "1.3.0" if device["type"] == "ap" else current,
            "fwReleaseLog": "Mock release notes",
        }

    def _upgrade(self, request: web.Request, body: Json) -> None:
        # Assumption: done at once; a real device reports Upgrading for minutes.
        latest = self._firmware(request, body)["lastFwVer"]
        self._device(request)["firmwareVersion"] = latest

    def _reboot(self, request: web.Request, _body: Json) -> None:
        # Assumption: back at once, only the uptime shows the reboot.
        self._device(request)["uptime"] = 0

    def _locate(self, request: web.Request, body: Json) -> None:
        """Accept the command; the integration never reads it back."""
        _LOGGER.info(
            "Locate %s: %s", self._device(request)["mac"], body["locateEnable"]
        )

    def _device_stats(self, _request: web.Request, _body: Json) -> list[Json]:
        # Switches and gateways nest the counters per port (coordinator.py).
        return [
            {"time": row["time"], "ports": [{"tx": row["tx"], "rx": row["rx"]}]}
            for row in SAMPLE_DEVICE_STATS_HOURLY
        ]

    # --- Access point and WLANs --------------------------------------------

    def _set_radio(self, _request: web.Request, body: Json) -> None:
        for band, setting in body.items():
            self.radio_config[band].update(setting)

    def _set_ssid_overrides(self, _request: web.Request, body: Json) -> None:
        for override in body["ssidOverrides"]:
            _find(self.ssid_overrides, ssidEntryId=override["ssidEntryId"]).update(
                override
            )

    def _ssid(self, request: web.Request, _body: Json) -> Json:
        return _find(self.ssids, ssidId=request.match_info["id"])

    def _optimization(self, _request: web.Request, _body: Json) -> Json:
        """Return status 2 (running) or 0 (completed), see api.py."""
        running = time.monotonic() < self._optimizing_until
        return {"status": 2 if running else 0, "beforeIndex": 55, "afterIndex": 80}

    def _optimize(self, _request: web.Request, body: Json) -> None:
        if body["optimizationStrategy"] not in (0, 1):
            raise ValueError(body)
        self._optimizing_until = time.monotonic() + OPTIMIZATION_SECONDS

    # --- Switch ------------------------------------------------------------

    def _set_port_override(self, _request: web.Request, body: Json) -> None:
        for port in body["portList"]:
            _find(self.ports, port=port).update(
                profileOverrideEnable=body["profileOverrideEnable"]
            )

    def _set_poe_mode(self, _request: web.Request, body: Json) -> None:
        for port in body["portList"]:
            row = _find(self.ports, port=port)
            if not row["profileOverrideEnable"]:
                raise ControllerError(-39737, "Profile override is disabled.")
            row["poe"] = body["poeMode"]

    def _patch_port(self, request: web.Request, body: Json) -> None:
        """Merge the fields; the checks are those api.py documents."""
        if not body.get("name"):
            raise ControllerError(
                -39855, "The length of the port or LAG name is invalid."
            )
        if not (body["profileId"] and body["operation"]):
            raise ValueError(body)
        _find(self.ports, port=int(request.match_info["port"])).update(
            body, portName=body["name"]
        )

    # --- Gateway -----------------------------------------------------------

    def _start_speed_test(self, _request: web.Request, body: Json) -> None:
        # Assumption: the result is there at once, a real test takes a while.
        if body["portUuidList"] != [WAN_PORT["portUuid"]]:
            raise ValueError(body)
        self.speed_test["time"] = int(time.time())

    # --- Clients -----------------------------------------------------------

    def _clients(self, _request: web.Request, body: Json) -> Json:
        """Return the v2 list; scope 0 all, 1 online, 2 offline, 3 blocked."""
        wanted: Callable[[Json], bool] = {
            0: lambda _client: True,
            1: lambda client: client["active"],
            2: lambda client: not client["active"],
            3: lambda client: client["blocked"],
        }[body["scope"]]
        return _page([client for client in self.clients if wanted(client)], body)

    def _clients_v1(self, request: web.Request, _body: Json) -> Json:
        """Return online clients without their block state (api.py)."""
        online = [
            {key: value for key, value in client.items() if key != "blocked"}
            for client in self.clients
            if client["active"]
        ]
        return _page(online, request.query)

    def _known_clients(self, request: web.Request, _body: Json) -> Json:
        """Return KnownClientVO rows (test_blocked_clients_v1.py)."""
        known = [
            {
                "mac": client["mac"],
                "name": client["name"],
                "block": client["blocked"],
                "lastSeen": int(time.time() * 1000),
                "wireless": client["wireless"],
                "guest": False,
            }
            for client in self.clients
        ]
        return _page(known, request.query)

    def _client_action(self, request: web.Request, _body: Json) -> None:
        client = _find(self.clients, mac=request.match_info["mac"])
        action = request.match_info["action"]
        if action == "reconnect":
            client["uptime"] = 0
        elif action in ("block", "unblock"):
            blocked = action == "block"
            client.update(blocked=blocked, active=not blocked)
        else:
            raise ControllerError(-1600, "Unsupported request path.")

    def _rename_client(self, request: web.Request, body: Json) -> None:
        _find(self.clients, mac=request.match_info["mac"])["name"] = body["name"]


def main() -> None:
    """Serve the mock on localhost until interrupted."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--port", type=int, default=8043)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    web.run_app(
        MockController().app(), host="127.0.0.1", port=args.port, access_log=None
    )


if __name__ == "__main__":
    main()
