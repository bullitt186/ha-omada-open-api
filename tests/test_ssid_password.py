"""Tests for the opt-in SSID password sensors.

Payload shape of ``GET .../wlans/{wlanId}/ssids/{ssidId}`` (Omada Open API
"Get SSID detail"), confirmed on a live controller with EAP670 APs: the key is
``result.pskSetting.securityKey``; ``security`` 3 is WPA-Personal and 0 is
open. The SSID list endpoint carries no key.
QR payload format: ZXing "Barcode Contents", Wi-Fi network config
(``WIFI:T:WPA;S:<ssid>;P:<password>;;``, ``\\ ; , : "`` escaped, ``H:true``
for a hidden network, ``T:nopass`` for an open one).
"""

from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.core import State
import pytest
from pytest_homeassistant_custom_component.common import (
    mock_restore_cache_with_extra_data,
)

from custom_components.omada_open_api import coordinator as coordinator_module
from custom_components.omada_open_api.api import OmadaApiError
from custom_components.omada_open_api.const import (
    CONF_ENABLE_SSID_PASSWORD_SENSORS,
    DEFAULT_SSID_PASSWORD_INTERVAL,
    DOMAIN,
)
from custom_components.omada_open_api.coordinator import OmadaSiteCoordinator
from custom_components.omada_open_api.ssid_password import (
    OmadaSsidPasswordSensor,
    password_fingerprint,
    setup_ssid_password_sensors,
    wifi_qr,
)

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


# --- QR payload ------------------------------------------------------------


def test_wifi_qr_formats() -> None:
    """Special characters are escaped; open and hidden networks are marked."""
    assert wifi_qr("Home", "pass") == "WIFI:T:WPA;S:Home;P:pass;;"
    assert (
        wifi_qr("My;Net", 'p:a,s"s\\') == 'WIFI:T:WPA;S:My\\;Net;P:p\\:a\\,s\\"s\\\\;;'
    )
    assert wifi_qr("Open", None) == "WIFI:T:nopass;S:Open;;"
    assert wifi_qr("Hid", "pw", hidden=True) == "WIFI:T:WPA;S:Hid;P:pw;H:true;;"


# --- sensor ----------------------------------------------------------------


def _site_coordinator(hass: HomeAssistant, passwords: dict) -> MagicMock:
    coordinator = MagicMock(spec=OmadaSiteCoordinator)
    coordinator.hass = hass
    coordinator.entry_site_id = "site_001"
    coordinator.data = {"ssid_passwords": passwords}
    coordinator.last_update_success = True
    return coordinator


def _entry(passwords: dict) -> dict:
    return {
        "ssid": passwords.get("ssid", "Home-Guest"),
        "password": passwords.get("password", "guestpass"),
        "security": 3,
        "hidden": False,
        "guest": True,
        "wlan_id": "wlan_1",
        "wlan_name": "Default",
    }


async def test_sensor_metadata_and_attributes(hass: HomeAssistant) -> None:
    """Unique ID, site device, timestamp class, attributes, recorder exclusion."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest")

    assert sensor.unique_id == "omada_open_api_site_001_ssid_ssid_guest_password"
    assert sensor.device_info == {"identifiers": {(DOMAIN, "site_site_001")}}
    assert sensor.translation_key == "ssid_password"
    assert sensor.translation_placeholders == {"ssid_name": "Home-Guest"}
    assert sensor.device_class is SensorDeviceClass.TIMESTAMP
    assert sensor.entity_category is EntityCategory.DIAGNOSTIC
    assert {"password", "wifi_qr"} <= sensor._unrecorded_attributes
    assert sensor.available is True
    assert sensor.extra_state_attributes == {
        "ssid": "Home-Guest",
        "password": "guestpass",
        "wifi_qr": "WIFI:T:WPA;S:Home-Guest;P:guestpass;;",
        "security": 3,
        "guest": True,
        "hidden": False,
        "wlan_name": "Default",
    }


async def test_sensor_unavailable_when_ssid_gone(hass: HomeAssistant) -> None:
    """Without a read key the sensor is unavailable and has no attributes."""
    coordinator = _site_coordinator(hass, {})
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest")
    assert sensor.available is False
    assert sensor.extra_state_attributes is None


async def test_sensor_time_moves_only_on_change(hass: HomeAssistant) -> None:
    """The state changes when the key or name changes, not on every poll."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest")
    sensor._check_change()
    first = sensor.native_value
    assert isinstance(first, dt.datetime)

    sensor._check_change()
    assert sensor.native_value == first

    coordinator.data = {"ssid_passwords": {"ssid_guest": _entry({"password": "new"})}}
    sensor._check_change()
    assert sensor.native_value is not None
    assert sensor.native_value > first


@pytest.mark.parametrize(
    ("stored_key", "keeps_time"),
    [("guestpass", True), ("oldpass", False)],
)
async def test_sensor_restart_is_not_a_change(
    hass: HomeAssistant, stored_key: str, keeps_time: bool
) -> None:
    """After a restart the stored fingerprint decides whether the key changed."""
    restored = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    entity_id = "sensor.home_guest_wi_fi_password"
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity_id, restored.isoformat()),
                {
                    "native_value": {
                        "__type": "<class 'datetime.datetime'>",
                        "isoformat": restored.isoformat(),
                    },
                    "native_unit_of_measurement": None,
                    "fingerprint": password_fingerprint("Home-Guest", stored_key),
                },
            )
        ],
    )
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest")
    sensor.hass = hass
    sensor.entity_id = entity_id
    await sensor.async_added_to_hass()

    assert (sensor.native_value == restored) is keeps_time
    stored = sensor.extra_restore_state_data.as_dict()
    assert stored["fingerprint"] == password_fingerprint("Home-Guest", "guestpass")


# --- platform setup --------------------------------------------------------


def _setup_entry() -> MagicMock:
    entry = MagicMock()
    entry.async_on_unload = MagicMock()
    return entry


async def test_setup_skipped_when_option_off(hass: HomeAssistant) -> None:
    """With the option off no listener and no entity is added."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    add = MagicMock()
    setup_ssid_password_sensors(_setup_entry(), {}, {"s": coordinator}, add)
    add.assert_not_called()
    coordinator.async_add_listener.assert_not_called()


async def test_setup_adds_each_ssid_once(hass: HomeAssistant) -> None:
    """Sensors are added for known SSIDs and later for new ones, never twice."""
    coordinator = _site_coordinator(hass, {"ssid_main": _entry({"ssid": "Home"})})
    add = MagicMock()
    setup_ssid_password_sensors(
        _setup_entry(),
        {CONF_ENABLE_SSID_PASSWORD_SENSORS: True},
        {"s": coordinator},
        add,
    )
    assert [e._ssid_id for e in add.call_args_list[0].args[0]] == ["ssid_main"]

    listener = coordinator.async_add_listener.call_args.args[0]
    coordinator.data = {
        "ssid_passwords": {
            "ssid_main": _entry({"ssid": "Home"}),
            "ssid_guest": _entry({}),
        }
    }
    listener()
    listener()
    assert add.call_count == 2
    assert [e._ssid_id for e in add.call_args_list[1].args[0]] == ["ssid_guest"]


async def test_sensor_name_change_alone_moves_time(hass: HomeAssistant) -> None:
    """Renaming the SSID with the same key also counts as a change."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest")
    sensor._check_change()
    first = sensor.native_value
    coordinator.data = {"ssid_passwords": {"ssid_guest": _entry({"ssid": "Visitors"})}}
    sensor._check_change()
    assert sensor.native_value is not None
    assert first is not None
    assert sensor.native_value > first


async def test_sensor_without_restore_data_starts_now(hass: HomeAssistant) -> None:
    """A new sensor with nothing to restore takes the first read as its time."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest")
    sensor.hass = hass
    sensor.entity_id = "sensor.new_wi_fi_password"
    before = dt.datetime.now(dt.UTC)
    await sensor.async_added_to_hass()
    assert sensor.native_value is not None
    assert sensor.native_value >= before
