"""Tests for the mock controller and the Home Assistant start script.

The real API client talks to the mock, so a path or a field the integration
expects and the mock lacks fails here.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
import datetime as dt
import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp.test_utils import TestServer
import pytest

from custom_components.omada_open_api.api import (
    OmadaApiClient,
    OmadaApiError,
    async_get_controller_id,
)

from .conftest import (
    SAMPLE_CLIENT_WIRED,
    SAMPLE_CLIENT_WIRELESS,
    SAMPLE_DEVICE_AP,
    SAMPLE_DEVICE_GATEWAY,
    SAMPLE_DEVICE_SWITCH,
    TEST_ACCESS_TOKEN,
    TEST_CLIENT_ID,
    TEST_CLIENT_SECRET,
    TEST_OMADA_ID,
    TEST_REFRESH_TOKEN,
    TEST_SITE_ID,
)
from .mock_controller import FORM_UNSUPPORTED_MSG, MockController

SITE = TEST_SITE_ID
AP = SAMPLE_DEVICE_AP["mac"]
SWITCH = SAMPLE_DEVICE_SWITCH["mac"]
GATEWAY = SAMPLE_DEVICE_GATEWAY["mac"]
PHONE = SAMPLE_CLIENT_WIRELESS["mac"]
DESKTOP = SAMPLE_CLIENT_WIRED["mac"]

type MakeClient = Callable[..., OmadaApiClient]


@pytest.fixture
def mock() -> MockController:
    return MockController()


@pytest.fixture
async def server(
    socket_enabled: None, mock: MockController
) -> AsyncGenerator[TestServer]:
    async with TestServer(mock.app()) as test_server:
        yield test_server


@pytest.fixture
async def session(server: TestServer) -> AsyncGenerator[aiohttp.ClientSession]:
    async with aiohttp.ClientSession(server.make_url("/")) as client_session:
        yield client_session


@pytest.fixture
def make_client(server: TestServer, session: aiohttp.ClientSession) -> MakeClient:
    def make(**overrides: Any) -> OmadaApiClient:
        return OmadaApiClient(
            **{
                "session": session,
                "token_update_callback": AsyncMock(),
                "api_url": str(server.make_url("/")),
                "omada_id": TEST_OMADA_ID,
                "client_id": TEST_CLIENT_ID,
                "client_secret": TEST_CLIENT_SECRET,
                "access_token": TEST_ACCESS_TOKEN,
                "refresh_token": TEST_REFRESH_TOKEN,
                "token_expires_at": dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
                **overrides,
            }
        )

    return make


@pytest.fixture
def client(make_client: MakeClient) -> OmadaApiClient:
    return make_client()


async def _device(client: OmadaApiClient, mac: str) -> dict[str, Any]:
    return next(d for d in await client.get_devices(SITE) if d["mac"] == mac)


async def _client_macs(client: OmadaApiClient, scope: int) -> list[str]:
    return [row["mac"] for row in await client.get_all_clients(SITE, scope=scope)]


async def _poe(client: OmadaApiClient) -> dict[int, int]:
    return {row["port"]: row["poe"] for row in await client.get_switch_ports_poe(SITE)}


async def _set_poe(client: OmadaApiClient) -> None:
    await client.set_port_profile_override(SITE, SWITCH, 2, enable=True)
    await client.set_port_poe_mode(SITE, SWITCH, 2, poe_enabled=True)


async def _acls(client: OmadaApiClient) -> dict[str, bool]:
    return {rule["id"]: rule["status"] for rule in await client.get_gateway_acls(SITE)}


async def _ssid_broadcast(client: OmadaApiClient) -> bool:
    (ssid,) = await client.get_site_ssids_comprehensive(SITE)
    detail = await client.get_ssid_detail(SITE, ssid["wlanId"], ssid["ssidId"])
    assert ssid["broadcast"] is detail["broadcast"]
    return detail["broadcast"]


async def _ap_ssid(client: OmadaApiClient) -> bool:
    overrides = await client.get_ap_ssid_overrides(SITE, AP)
    return overrides["ssidOverrides"][0]["ssidEnable"]


async def test_every_poll_of_the_integration_is_answered(
    mock: MockController, client: OmadaApiClient, server: TestServer
) -> None:
    """No request of the setup and polling cycle is unknown to the mock."""
    assert (
        await async_get_controller_id(client.session, str(server.make_url("/")))
        == TEST_OMADA_ID
    )
    assert [site["siteId"] for site in await client.get_sites()] == [SITE]
    macs = [device["mac"] for device in await client.get_devices(SITE)]
    assert macs == [AP, SWITCH, GATEWAY]
    assert len(await client.get_device_uplink_info(SITE, macs)) == 2
    (stats,) = await client.get_device_client_stats(SITE, [AP])
    # The wireless sample client uses channel 36.
    assert (stats["clientNum"], stats["clientNum2g"], stats["clientNum5g"]) == (1, 0, 1)
    assert (await client.get_poe_usage(SITE))[0]["mac"] == SWITCH
    assert await client.get_switch_port_details(SITE) == [{"mac": SWITCH}]
    assert "wp2g" in await client.get_ap_radios(SITE, AP)
    assert (await client.get_gateway_info(SITE, GATEWAY))["temp"] is not None
    assert len(await client.get_gateway_wan_status(SITE, GATEWAY)) == 2
    (tunnel,) = await client.get_vpn_s2s_stats(SITE)
    (vpn_server,) = await client.get_vpn_server_stats(SITE)
    assert await client.get_vpn_client_stats(SITE)
    assert await client.get_vpn_s2s_peers(SITE, tunnel["id"]) == []
    assert await client.get_vpn_server_clients(SITE, vpn_server["id"]) == []
    (port,) = await client.get_gateway_wan_speed_test_ports(SITE, GATEWAY)
    assert await client.get_gateway_wan_speed_test_result(SITE, GATEWAY)
    assert await client.get_gateway_wan_speed_test_history(
        SITE, GATEWAY, port["portUuid"]
    )
    stats = await client.get_device_stats(
        SITE, SWITCH, "switch", "hourly", 0, 1, ["tx", "rx"]
    )
    assert stats[0]["ports"][0]["tx"] > 0
    assert await client.get_threat_management(site_id=SITE, start_time=0, end_time=1)
    assert await client.check_write_access(SITE) is True
    assert mock.unknown_requests == []


@pytest.mark.parametrize(
    ("write", "read", "before", "after"),
    [
        (
            lambda c: c.set_led_setting(SITE, enable=False),
            lambda c: c.get_led_setting(SITE),
            {"enable": True},
            {"enable": False},
        ),
        (
            lambda c: c.set_ap_led_setting(SITE, AP, led_setting=0),
            lambda c: c.get_ap_led_setting(SITE, AP),
            {"ledSetting": 2},
            {"ledSetting": 0},
        ),
        (
            lambda c: c.set_ap_radio_enabled(SITE, AP, band="5g", enabled=True),
            lambda c: c.get_ap_radio_config(SITE, AP),
            {
                "radioSetting2g": {"radioEnable": True},
                "radioSetting5g": {"radioEnable": False},
            },
            {
                "radioSetting2g": {"radioEnable": True},
                "radioSetting5g": {"radioEnable": True},
            },
        ),
        (_set_poe, _poe, {1: 1, 2: 0}, {1: 1, 2: 1}),
        (
            lambda c: c.set_port_poe_via_port_patch(SITE, SWITCH, 1, poe_enabled=False),
            _poe,
            {1: 1, 2: 0},
            {1: 0, 2: 0},
        ),
        (
            lambda c: c.update_ssid_basic_config(
                SITE, "wlan_001", "ssid_001", {"broadcast": False}
            ),
            _ssid_broadcast,
            True,
            False,
        ),
        (
            lambda c: c.update_ap_ssid_override(SITE, AP, 1, "Corporate WiFi", False),
            _ap_ssid,
            True,
            False,
        ),
        (
            lambda c: c.set_gateway_acl_status(SITE, "acl-2", enabled=True),
            _acls,
            {"acl-1": True, "acl-2": False},
            {"acl-1": True, "acl-2": True},
        ),
        (
            lambda c: c.block_client(SITE, PHONE),
            lambda c: _client_macs(c, 1),
            [PHONE, DESKTOP],
            [DESKTOP],
        ),
        (
            lambda c: c.block_client(SITE, PHONE),
            lambda c: _client_macs(c, 3),
            [],
            [PHONE],
        ),
    ],
)
async def test_a_write_shows_in_later_reads(
    client: OmadaApiClient,
    write: Callable[[OmadaApiClient], Awaitable[None]],
    read: Callable[[OmadaApiClient], Awaitable[Any]],
    before: Any,
    after: Any,
) -> None:
    assert await read(client) == before
    await write(client)
    assert await read(client) == after


async def test_client_and_device_commands(client: OmadaApiClient) -> None:
    await client.block_client(SITE, PHONE)
    assert await _client_macs(client, 0) == [PHONE, DESKTOP]
    assert await _client_macs(client, 2) == [PHONE]
    known = {row["mac"]: row["block"] for row in await client.get_known_clients(SITE)}
    assert known == {PHONE: True, DESKTOP: False}
    await client.unblock_client(SITE, PHONE)
    assert await _client_macs(client, 1) == [PHONE, DESKTOP]

    await client.rename_client(SITE, PHONE, "Tablet")
    await client.reconnect_client(SITE, PHONE)
    phone = (await client.get_all_clients(SITE))[0]
    assert (phone["name"], phone["uptime"]) == ("Tablet", 0)

    await client.reboot_device(SITE, SWITCH)
    await client.locate_device(SITE, SWITCH, enable=True)
    switch = await _device(client, SWITCH)
    # binary_sensor.py reads status 1 as online.
    assert (switch["uptime"], switch["status"]) == (0, 1)
    assert (await _device(client, GATEWAY))["uptime"] != 0

    firmware = await client.get_firmware_info(SITE, AP)
    assert firmware["curFwVer"] != firmware["lastFwVer"]
    unchanged = await client.get_firmware_info(SITE, SWITCH)
    assert unchanged["curFwVer"] == unchanged["lastFwVer"]
    await client.start_online_upgrade(SITE, AP)
    assert (await _device(client, AP))["firmwareVersion"] == firmware["lastFwVer"]

    port = (await client.get_gateway_wan_speed_test_ports(SITE, GATEWAY))[0]["portUuid"]
    old = await client.get_gateway_wan_speed_test_history(SITE, GATEWAY, port)
    await client.trigger_gateway_wan_speed_test(SITE, GATEWAY, [port])
    new = await client.get_gateway_wan_speed_test_history(SITE, GATEWAY, port)
    assert old
    assert new
    assert new["time"] > old["time"]


async def test_wlan_optimization_runs_and_completes(
    client: OmadaApiClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Status 2 while it runs, 0 when it is done (api.py)."""

    async def status() -> int:
        return (await client.get_wlan_optimization_status(SITE))["status"]

    assert await status() == 0
    await client.start_wlan_optimization(SITE)
    assert await status() == 2
    monkeypatch.setattr("tests.mock_controller.OPTIMIZATION_SECONDS", 0)
    await client.start_wlan_optimization(SITE)
    assert await status() == 0
    with pytest.raises(OmadaApiError) as err:
        await client.start_wlan_optimization(SITE, strategy=2)
    assert err.value.error_code == -1001


async def test_lists_are_paged(client: OmadaApiClient) -> None:
    page = await client.get_clients(SITE, page=2, page_size=1)
    assert [row["mac"] for row in page["data"]] == [DESKTOP]
    assert (page["totalRows"], page["currentPage"]) == (2, 2)


async def test_unknown_requests_are_rejected_and_recorded(
    mock: MockController, client: OmadaApiClient
) -> None:
    with pytest.raises(OmadaApiError) as err:
        await client.get_applications(SITE)
    assert err.value.error_code == -1600
    (request,) = mock.unknown_requests
    assert request.startswith("GET /openapi/v1/")
    assert "/applicationControl/applications?page=1" in request


@pytest.mark.parametrize(
    ("call", "code"),
    [
        (lambda c: c.reboot_device(SITE, "02-00-00-00-00-01"), -1001),
        (lambda c: c.trigger_gateway_wan_speed_test(SITE, GATEWAY, ["x"]), -1001),
        # The override of port 2 is off, see POE_PORT_PATCH_FALLBACK_ERRORS.
        (lambda c: c.set_port_poe_mode(SITE, SWITCH, 2, poe_enabled=True), -39737),
    ],
)
async def test_invalid_writes_are_rejected(
    client: OmadaApiClient,
    call: Callable[[OmadaApiClient], Awaitable[None]],
    code: int,
) -> None:
    with pytest.raises(OmadaApiError) as err:
        await call(client)
    assert err.value.error_code == code


@pytest.mark.parametrize(
    ("missing", "code"), [("name", -39855), ("profileId", -1001), ("operation", -1001)]
)
async def test_port_patch_needs_these_fields(
    session: aiohttp.ClientSession, missing: str, code: int
) -> None:
    """The controller rejects a port PATCH without them (api.py)."""
    body = {"name": "Port 1", "profileId": "profile_all", "operation": "switching"}
    response = await session.patch(
        f"/openapi/v1/{TEST_OMADA_ID}/sites/{SITE}/switches/{SWITCH}/ports/1",
        json={**body, missing: ""},
        headers={"Authorization": f"AccessToken={TEST_ACCESS_TOKEN}"},
    )
    assert (await response.json())["errorCode"] == code


async def test_failures_can_be_set_and_cleared(
    client: OmadaApiClient, session: aiohttp.ClientSession
) -> None:
    async def fail(**failure: Any) -> int:
        return (await session.post("/mock/fail", json=failure)).status

    assert await fail(path="PUT .*/led$", error_code=-1005) == 200
    assert await client.get_led_setting(SITE) == {"enable": True}
    assert await client.check_write_access(SITE) is False

    # HTTP 404 on the v2 list makes the client use the v1 list (api.py).
    assert await fail(path="/openapi/v2/.*/clients$", status=404) == 200
    rows = await client.get_all_clients(SITE)
    assert client.uses_v1_clients
    assert len(rows) == 2
    assert "blocked" not in rows[0]

    assert await fail(path="/sites$", delay=5) == 200
    with pytest.raises(TimeoutError):
        await session.get(
            f"/openapi/v1/{TEST_OMADA_ID}/sites",
            timeout=aiohttp.ClientTimeout(total=0.1),
        )

    await session.delete("/mock/fail")
    assert await client.check_write_access(SITE) is True
    assert await client.get_sites()


@pytest.mark.parametrize(
    "failure",
    [
        {"status": 500},
        {"path": "x"},
        {"path": "x", "code": 1},
        {"path": "(", "delay": 1},
    ],
)
async def test_malformed_failures_are_refused(
    mock: MockController, session: aiohttp.ClientSession, failure: dict[str, Any]
) -> None:
    assert (await session.post("/mock/fail", json=failure)).status == 400
    assert mock.failures == []


async def test_token_flow(
    make_client: MakeClient, session: aiohttp.ClientSession
) -> None:
    """Both grants work; a rejected refresh falls back to the credentials."""
    refreshed = make_client(access_token="old")
    assert await refreshed.get_sites()
    fallback = make_client(access_token="old", refresh_token="old")
    assert await fallback.get_sites()
    with pytest.raises(OmadaApiError):
        await make_client(
            access_token="old", refresh_token="old", client_secret="wrong"
        ).get_sites()

    async def refresh_error(token: str, encoding: str) -> int:
        data = {
            "client_id": TEST_CLIENT_ID,
            "client_secret": TEST_CLIENT_SECRET,
            "refresh_token": token,
        }
        response = await session.post(
            "/openapi/authorize/token?grant_type=refresh_token", **{encoding: data}
        )
        return (await response.json())["errorCode"]

    assert await refresh_error(TEST_REFRESH_TOKEN, "data") == 0
    assert await refresh_error("old", "data") == -44114
    # GH #63: a refresh with a JSON body is rejected.
    assert await refresh_error(TEST_REFRESH_TOKEN, "json") == -1001


FORM = ("refresh_token", "application/x-www-form-urlencoded")
JSON = ("refresh_token", "application/json")
LOGIN = ("client_credentials", "application/json")


@pytest.mark.parametrize(
    ("kind", "first", "later", "body_used"),
    [
        # GH #63: one form-encoded request each time.
        ("form", [FORM], [FORM], "form-encoded"),
        # GH #292: refused once, then JSON straight away.
        ("json", [FORM, JSON], [JSON], "JSON"),
    ],
)
async def test_refresh_uses_the_body_the_controller_takes(
    mock: MockController,
    make_client: MakeClient,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    first: list[tuple[str, str]],
    later: list[tuple[str, str]],
    body_used: str,
) -> None:
    """No login is needed, and a new instance starts with form data again."""
    caplog.set_level(logging.DEBUG, "custom_components.omada_open_api")
    mock.refresh_body = kind
    persist = AsyncMock()
    client = make_client(token_update_callback=persist)

    for expected in (first, later, later):
        mock.token_requests.clear()
        await client._auth.handle_auth_failure()
        assert mock.token_requests == expected

    assert await client.get_sites()
    assert persist.await_count == 3
    assert f"Token refresh succeeded with a {body_used} body" in caplog.text
    assert "falling back" not in caplog.text

    mock.token_requests.clear()
    await make_client()._auth.handle_auth_failure()
    assert mock.token_requests[0] == FORM


@pytest.mark.parametrize(
    ("kind", "refresh_token", "requests", "code"),
    [
        # Neither body is accepted.
        ("none", TEST_REFRESH_TOKEN, [FORM, JSON, LOGIN], -1001),
        # The body is fine, the refresh token is not.
        ("json", "old-secret-token", [FORM, JSON, LOGIN], -44114),
        # Refused for another reason: no JSON try.
        ("form", "old-secret-token", [FORM, LOGIN], -44114),
    ],
)
async def test_refused_refresh_falls_back_to_one_login(
    mock: MockController,
    make_client: MakeClient,
    caplog: pytest.LogCaptureFixture,
    kind: str,
    refresh_token: str,
    requests: list[tuple[str, str]],
    code: int,
) -> None:
    """Each refresh tries form data first, as no JSON refresh has worked."""
    caplog.set_level(logging.DEBUG, "custom_components.omada_open_api")
    mock.refresh_body = kind
    client = make_client(refresh_token=refresh_token)

    await client._auth.handle_auth_failure()

    assert mock.token_requests == requests
    assert await client.get_sites()
    assert f"Token refresh failed (error {code}: " in caplog.text
    assert TEST_CLIENT_SECRET not in caplog.text
    assert refresh_token not in caplog.text

    if kind == "none":
        mock.token_requests.clear()
        await client._auth.handle_auth_failure()
        assert mock.token_requests == requests


@pytest.mark.parametrize(
    ("failure", "logged"),
    [
        # Another -1001, without a word about the Content-Type.
        ({"error_code": -1001}, "Token refresh failed (error -1001: Mock failure)"),
        ({"status": 401}, "HTTP 401 during token refresh"),
        ({"status": 500}, "Token refresh returned HTTP 500"),
    ],
)
async def test_other_refusals_are_not_repeated_as_json(
    mock: MockController,
    make_client: MakeClient,
    caplog: pytest.LogCaptureFixture,
    failure: dict[str, Any],
    logged: str,
) -> None:
    caplog.set_level(logging.INFO, "custom_components.omada_open_api")
    mock.add_failure({"path": "authorize/token", **failure})
    client = make_client()
    with (
        patch.object(client._auth, "_get_fresh_tokens") as login,
        patch.object(
            client._auth,
            "_post_refresh_grant",
            wraps=client._auth._post_refresh_grant,
        ) as refresh,
    ):
        await client._auth.handle_auth_failure()
    refresh.assert_awaited_once_with(as_json=False)
    login.assert_awaited_once_with()
    assert logged in caplog.text


async def test_the_content_type_message_counts_only_with_code_1001(
    make_client: MakeClient,
) -> None:
    """Another code is an error as before, without a JSON try."""
    client = make_client()
    answer = (200, {"errorCode": -1600, "msg": FORM_UNSUPPORTED_MSG})
    with (
        patch.object(client._auth, "_post_refresh_grant", return_value=answer) as post,
        pytest.raises(OmadaApiError, match="code: -1600"),
    ):
        await client._auth.handle_auth_failure()
    post.assert_awaited_once_with(as_json=False)


@pytest.mark.parametrize("code", [-1001, -1600])
async def test_a_refused_json_refresh_falls_back_whatever_the_code(
    mock: MockController, make_client: MakeClient, code: int
) -> None:
    """Also once the instance sends JSON first; nothing is sent twice."""
    mock.refresh_body = "json"
    client = make_client()
    await client._auth.handle_auth_failure()

    async def refuse(*, as_json: bool) -> tuple[int, dict[str, Any]]:
        return 200, {"errorCode": code, "msg": FORM_UNSUPPORTED_MSG}

    with (
        patch.object(client._auth, "_get_fresh_tokens") as login,
        patch.object(client._auth, "_post_refresh_grant", side_effect=refuse) as post,
    ):
        await client._auth.handle_auth_failure()
    post.assert_awaited_once_with(as_json=True)
    login.assert_awaited_once_with()
