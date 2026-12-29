"""Tests for reading the SSID pre-shared keys (opt-in).

Payload shape of ``GET .../wlans/{wlanId}/ssids/{ssidId}`` (Omada Open API
"Get SSID detail"), confirmed on a live controller with EAP670 APs: the key is
``result.pskSetting.securityKey``; ``security`` 3 is WPA-Personal and 0 is
open. The SSID list endpoint carries no key.
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.omada_open_api import coordinator as coordinator_module
from custom_components.omada_open_api.api import OmadaApiError
from custom_components.omada_open_api.const import DEFAULT_SSID_PASSWORD_INTERVAL
from custom_components.omada_open_api.coordinator import OmadaSiteCoordinator

from .conftest import TEST_SITE_ID, TEST_SITE_NAME

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

MAIN = {"ssidId": "ssid_main", "wlanId": "wlan_1", "ssidName": "Home"}
GUEST = {"ssidId": "ssid_guest", "wlanId": "wlan_1", "ssidName": "Home-Guest"}


def _detail(name: str, key: str | None, security: int = 3, **extra: object) -> dict:
    detail: dict = {"name": name, "security": security, "broadcast": True}
    detail.update(extra)
    if key is not None:
        detail["pskSetting"] = {"securityKey": key, "versionPsk": 2}
    return detail


def _coordinator(
    hass: HomeAssistant, details: dict, *, enabled: bool = True
) -> OmadaSiteCoordinator:
    api = MagicMock()

    async def get_detail(site_id: str, wlan_id: str, ssid_id: str) -> dict:
        value = details[ssid_id]
        if isinstance(value, Exception):
            raise value
        return value  # type: ignore[no-any-return]

    api.get_ssid_detail = AsyncMock(side_effect=get_detail)
    return OmadaSiteCoordinator(
        hass=hass,
        api_client=api,
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
        enable_ssid_passwords=enabled,
    )


# --- coordinator -----------------------------------------------------------


async def test_disabled_by_default_reads_nothing(hass: HomeAssistant) -> None:
    """Without the option the detail endpoint is never called."""
    coord = OmadaSiteCoordinator(
        hass=hass,
        api_client=MagicMock(get_ssid_detail=AsyncMock()),
        site_id=TEST_SITE_ID,
        site_name=TEST_SITE_NAME,
    )
    assert await coord._maybe_refresh_ssid_passwords([MAIN]) == {}
    coord.api_client.get_ssid_detail.assert_not_called()


async def test_reads_key_and_fields_per_ssid(hass: HomeAssistant) -> None:
    """Each SSID's key comes from pskSetting.securityKey of its detail."""
    coord = _coordinator(
        hass,
        {
            "ssid_main": _detail("Home", "mainpass1"),
            "ssid_guest": _detail("Home-Guest", "guestpass", guestNetEnable=True),
        },
    )
    result = await coord._maybe_refresh_ssid_passwords([MAIN, GUEST])
    assert result["ssid_main"]["password"] == "mainpass1"
    assert result["ssid_main"]["guest"] is False
    assert result["ssid_guest"] == {
        "ssid": "Home-Guest",
        "password": "guestpass",
        "security": 3,
        "hidden": False,
        "guest": True,
        "wlan_id": "wlan_1",
        "wlan_name": None,
    }
    coord.api_client.get_ssid_detail.assert_any_await(
        TEST_SITE_ID, "wlan_1", "ssid_guest"
    )


async def test_open_network_has_no_password(hass: HomeAssistant) -> None:
    """An open SSID (security 0) carries no pskSetting."""
    coord = _coordinator(hass, {"ssid_main": _detail("Home", None, security=0)})
    result = await coord._maybe_refresh_ssid_passwords([MAIN])
    assert result["ssid_main"]["password"] is None


async def test_reads_again_only_after_interval(hass: HomeAssistant) -> None:
    """Within the interval the cached keys are returned without requests."""
    details = {"ssid_main": _detail("Home", "one")}
    coord = _coordinator(hass, details)
    await coord._maybe_refresh_ssid_passwords([MAIN])
    details["ssid_main"] = _detail("Home", "two")

    cached = await coord._maybe_refresh_ssid_passwords([MAIN])
    assert cached["ssid_main"]["password"] == "one"
    assert coord.api_client.get_ssid_detail.await_count == 1

    assert coord._last_ssid_password_check is not None
    coord._last_ssid_password_check -= dt.timedelta(
        seconds=DEFAULT_SSID_PASSWORD_INTERVAL
    )
    fresh = await coord._maybe_refresh_ssid_passwords([MAIN])
    assert fresh["ssid_main"]["password"] == "two"
    assert coord.api_client.get_ssid_detail.await_count == 2


async def test_failed_read_keeps_last_key_and_gone_ssid_is_dropped(
    hass: HomeAssistant,
) -> None:
    """A failing SSID keeps its last key; an SSID no longer listed is removed."""
    details: dict = {
        "ssid_main": _detail("Home", "one"),
        "ssid_guest": _detail("Home-Guest", "g1"),
    }
    coord = _coordinator(hass, details)
    await coord._maybe_refresh_ssid_passwords([MAIN, GUEST])

    details["ssid_main"] = OmadaApiError("timeout")
    coord._last_ssid_password_check = None
    result = await coord._maybe_refresh_ssid_passwords([MAIN])
    assert result == {"ssid_main": coord._ssid_passwords["ssid_main"]}
    assert result["ssid_main"]["password"] == "one"


async def test_ssid_without_ids_is_skipped(hass: HomeAssistant) -> None:
    """SSIDs missing ssidId or wlanId are not requested."""
    coord = _coordinator(hass, {})
    result = await coord._maybe_refresh_ssid_passwords([{"ssidId": "x"}, {}])
    assert result == {}
    coord.api_client.get_ssid_detail.assert_not_called()


async def test_detail_name_wins_and_wlan_name_from_list(hass: HomeAssistant) -> None:
    """A renamed SSID shows its current name; the WLAN group name is kept."""
    coord = _coordinator(hass, {"ssid_main": _detail("Home-New", "k")})
    listed = {**MAIN, "wlanName": "Default"}
    result = await coord._maybe_refresh_ssid_passwords([listed])
    assert result["ssid_main"]["ssid"] == "Home-New"
    assert result["ssid_main"]["wlan_name"] == "Default"


async def test_hidden_and_name_fallback(hass: HomeAssistant) -> None:
    """broadcast False marks the SSID hidden; a missing name uses the list name."""
    detail = _detail("", "k", broadcast=False)
    coord = _coordinator(hass, {"ssid_main": detail})
    result = await coord._maybe_refresh_ssid_passwords([MAIN])
    assert result["ssid_main"]["hidden"] is True
    assert result["ssid_main"]["ssid"] == "Home"


async def test_one_bad_ssid_does_not_stop_the_others(hass: HomeAssistant) -> None:
    """An SSID without IDs or with a failing read does not end the round."""
    coord = _coordinator(
        hass,
        {
            "ssid_main": OmadaApiError("denied"),
            "ssid_guest": _detail("Home-Guest", "g1"),
        },
    )
    result = await coord._maybe_refresh_ssid_passwords([{}, MAIN, GUEST])
    assert result == {"ssid_guest": result["ssid_guest"]}
    assert result["ssid_guest"]["password"] == "g1"


async def test_reads_again_exactly_at_interval(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At exactly the interval the keys are read again, one second before not."""
    start = dt.datetime(2026, 12, 8, 12, 0, tzinfo=dt.UTC)
    now = [start]
    monkeypatch.setattr(coordinator_module.dt_util, "utcnow", lambda: now[0])
    coord = _coordinator(hass, {"ssid_main": _detail("Home", "one")})
    await coord._maybe_refresh_ssid_passwords([MAIN])

    now[0] = start + dt.timedelta(seconds=DEFAULT_SSID_PASSWORD_INTERVAL - 1)
    await coord._maybe_refresh_ssid_passwords([MAIN])
    assert coord.api_client.get_ssid_detail.await_count == 1

    now[0] = start + dt.timedelta(seconds=DEFAULT_SSID_PASSWORD_INTERVAL)
    await coord._maybe_refresh_ssid_passwords([MAIN])
    assert coord.api_client.get_ssid_detail.await_count == 2


async def test_failure_is_logged_once_and_recovery_reported(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """A failing read is logged with its reason; a later success says so."""
    details: dict = {"ssid_main": OmadaApiError("denied")}
    coord = _coordinator(hass, details)
    with caplog.at_level(logging.DEBUG):
        await coord._maybe_refresh_ssid_passwords([MAIN])
        assert f"Failed to read SSID passwords for site {TEST_SITE_NAME}: denied" in [
            r.getMessage() for r in caplog.records
        ]
        details["ssid_main"] = _detail("Home", "one")
        coord._last_ssid_password_check = None
        await coord._maybe_refresh_ssid_passwords([MAIN])
    assert f"Fetching SSID passwords for site {TEST_SITE_NAME} works again" in (
        caplog.text
    )


async def test_failed_ssid_list_keeps_key(hass: HomeAssistant) -> None:
    """A failed SSID list request keeps the keys read before."""
    coord = _coordinator(hass, {"ssid_main": _detail("Home", "pw-one-123")})
    await coord._maybe_refresh_ssid_passwords([MAIN])
    coord.api_client.get_site_ssids_comprehensive = AsyncMock(
        side_effect=OmadaApiError("boom")
    )
    coord._last_ssid_password_check = None
    ssids = await coord._fetch_site_ssids()
    data = await coord._maybe_refresh_ssid_passwords(ssids)
    assert data["ssid_main"]["password"] == "pw-one-123"
    # The next poll still re-reads: a failed list does not start the interval.
    assert coord._last_ssid_password_check is None


async def test_empty_ssid_list_drops_keys(hass: HomeAssistant) -> None:
    """A successful but empty SSID list drops the keys of SSIDs that are gone."""
    coord = _coordinator(hass, {"ssid_main": _detail("Home", "pw-one-123")})
    await coord._maybe_refresh_ssid_passwords([MAIN])
    coord._last_ssid_password_check = None
    assert await coord._maybe_refresh_ssid_passwords([]) == {}
