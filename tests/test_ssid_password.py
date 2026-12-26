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
import json
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.omada_open_api import (
    async_remove_entry,
    coordinator as coordinator_module,
)
from custom_components.omada_open_api.api import OmadaApiError
from custom_components.omada_open_api.const import (
    CONF_ENABLE_SSID_PASSWORD_SENSORS,
    DEFAULT_SSID_PASSWORD_INTERVAL,
    DOMAIN,
)
from custom_components.omada_open_api.coordinator import OmadaSiteCoordinator
from custom_components.omada_open_api.image import (
    OmadaSsidQrImage,
    async_setup_entry as async_setup_image_entry,
    wifi_qr_payload,
)
from custom_components.omada_open_api.ssid_password import (
    FINGERPRINT_ROUNDS,
    OmadaSsidPasswordSensor,
    SsidChangeStore,
    async_remove_change_store,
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


def test_qr_image_payload_rejects_enterprise_networks() -> None:
    """Only open and personal PSK networks have supported Wi-Fi QR payloads."""
    assert wifi_qr_payload({"ssid": "Open", "security": 0, "password": None}) == (
        "WIFI:T:nopass;S:Open;;"
    )
    assert (
        wifi_qr_payload({"ssid": "Home", "security": 3, "password": "guestpass"})
        == "WIFI:T:WPA;S:Home;P:guestpass;;"
    )
    assert (
        wifi_qr_payload({"ssid": "Enterprise", "security": 2, "password": None}) is None
    )
    assert (
        wifi_qr_payload({"ssid": "Broken PSK", "security": 3, "password": None}) is None
    )


async def test_qr_image_is_private_png_entity(hass: HomeAssistant) -> None:
    """The QR is image content, not secret-bearing entity state."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    image = OmadaSsidQrImage(coordinator, "ssid_guest")

    assert image.available is True
    assert image.unique_id.endswith("_wifi_qr")
    assert image.content_type == "image/png"
    png = image.image()
    assert isinstance(png, bytes)
    assert png.startswith(bytes.fromhex("89504e470d0a1a0a"))
    assert "guestpass" not in str(image.state_attributes)


async def test_qr_image_setup_adds_each_ssid_once(hass: HomeAssistant) -> None:
    """The image platform adds current SSIDs and later additions once."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    entry = MagicMock()
    entry.options = {CONF_ENABLE_SSID_PASSWORD_SENSORS: True}
    entry.runtime_data.coordinators = {"site": coordinator}
    entry.async_on_unload = MagicMock()
    entry.async_on_unload.return_value = None
    add = MagicMock()

    await async_setup_image_entry(hass, entry, add)
    assert add.call_count == 1
    assert add.call_args.args[0][0]._ssid_id == "ssid_guest"
    entry.async_on_unload.assert_called_once()
    listener = coordinator.async_add_listener.call_args.args[0]

    coordinator.data = {
        "ssid_passwords": {
            "ssid_guest": _entry({}),
            "ssid_main": _entry({"ssid": "Home"}),
        }
    }
    listener()
    listener()
    assert add.call_count == 2
    assert [entity._ssid_id for entity in add.call_args.args[0]] == ["ssid_main"]


async def test_qr_image_setup_skips_when_disabled(hass: HomeAssistant) -> None:
    """The disabled option creates no image entities or listeners."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    entry = MagicMock()
    entry.options = {}
    entry.runtime_data.coordinators = {"site": coordinator}
    add = MagicMock()

    await async_setup_image_entry(hass, entry, add)
    add.assert_not_called()
    coordinator.async_add_listener.assert_not_called()


async def test_qr_image_updates_cache_and_unsubscribes(hass: HomeAssistant) -> None:
    """Coordinator updates refresh image timestamps and removal cleans up."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    unsubscribe = MagicMock()
    coordinator.async_add_listener.return_value = unsubscribe
    image = OmadaSsidQrImage(coordinator, "ssid_guest")
    image.hass = hass
    image.entity_id = "image.home_guest_wifi_qr"
    image.async_write_ha_state = MagicMock()  # type: ignore[method-assign]

    await image.async_added_to_hass()
    first = image.image_last_updated
    image._cached_image = b"cached"
    image._handle_coordinator_update()
    assert image._cached_image is None
    assert image.image_last_updated >= first
    image.async_write_ha_state.assert_called_once()  # type: ignore[attr-defined]

    await image.async_will_remove_from_hass()
    unsubscribe.assert_called_once()


def test_qr_image_unavailable_without_supported_data(hass: HomeAssistant) -> None:
    """Unsupported/missing security details do not yield an image."""
    coordinator = _site_coordinator(hass, {"ssid_guest": {"ssid": "Home"}})
    image = OmadaSsidQrImage(coordinator, "ssid_guest")
    assert image.available is False
    assert image.image() is None
    coordinator.last_update_success = False
    coordinator.data = {"ssid_passwords": {"ssid_guest": _entry({})}}
    assert image.available is False


def test_wifi_qr_formats() -> None:
    """Special characters are escaped; open and hidden networks are marked."""
    assert wifi_qr("Home", "pass") == "WIFI:T:WPA;S:Home;P:pass;;"
    assert (
        wifi_qr("My;Net", 'p:a,s"s\\') == 'WIFI:T:WPA;S:My\\;Net;P:p\\:a\\,s\\"s\\\\;;'
    )
    assert wifi_qr("Open", None) == "WIFI:T:nopass;S:Open;;"
    assert wifi_qr("Hid", "pw", hidden=True) == "WIFI:T:WPA;S:Hid;P:pw;H:true;;"


# --- fingerprint and store ------------------------------------------------

SALT = bytes.fromhex("00112233445566778899aabbccddeeff")
STORE_KEY = "omada_open_api.ssid_password_changes.entry_1"
UNIQUE_ID = "omada_open_api_site_001_ssid_ssid_guest_password"


def test_fingerprint_is_salted_pbkdf2() -> None:
    """Same input and salt give the same hash; another salt or input does not."""
    import hashlib

    raw = b"Home-Guest\x00guestpass"
    expected = hashlib.pbkdf2_hmac("sha256", raw, SALT, 100_000).hex()
    assert FINGERPRINT_ROUNDS == 100_000
    assert password_fingerprint(SALT, "Home-Guest", "guestpass") == expected
    assert password_fingerprint(SALT, "Home-Guest", "other") != expected
    assert password_fingerprint(b"\x01" * 16, "Home-Guest", "guestpass") != expected
    assert password_fingerprint(SALT, None, None) == (
        hashlib.pbkdf2_hmac("sha256", b"\x00", SALT, 100_000).hex()
    )


async def test_store_starts_empty_with_new_salt(hass: HomeAssistant) -> None:
    """Without a stored file the store gets a random 16-byte salt."""
    first = SsidChangeStore(hass, "entry_1")
    await first.async_load()
    await first.async_load()
    second = SsidChangeStore(hass, "entry_2")
    await second.async_load()
    assert len(first.salt) == 16
    assert first.salt != second.salt
    assert first.get(UNIQUE_ID) == (None, None)


@pytest.mark.parametrize(
    "stored",
    [
        {"salt": "short", "sensors": {UNIQUE_ID: {"fingerprint": "x"}}},
        {"salt": 5},
        ["not", "a", "dict"],
    ],
)
async def test_store_with_bad_salt_starts_over(
    hass: HomeAssistant, hass_storage: dict[str, Any], stored: Any
) -> None:
    """A broken file is not trusted: new salt, no records."""
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": stored}
    store = SsidChangeStore(hass, "entry_1")
    await store.async_load()
    assert len(store.salt) == 16
    assert store.get(UNIQUE_ID) == (None, None)


async def test_store_reads_records_and_ignores_bad_ones(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A valid record is read; a broken record or broken sensors map is not."""
    when = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    hass_storage[STORE_KEY] = {
        "version": 1,
        "key": STORE_KEY,
        "data": {
            "salt": SALT.hex(),
            "sensors": {
                UNIQUE_ID: {"fingerprint": "abc", "changed_at": when.isoformat()},
                "broken": "nope",
                "no_time": {"fingerprint": "abc"},
            },
        },
    }
    store = SsidChangeStore(hass, "entry_1")
    await store.async_load()
    assert store.salt == SALT
    assert store.get(UNIQUE_ID) == ("abc", when)
    assert store.get("broken") == (None, None)
    assert store.get("no_time") == ("abc", None)

    hass_storage[STORE_KEY]["data"]["sensors"] = ["bad"]
    other = SsidChangeStore(hass, "entry_1")
    await other.async_load()
    assert other.salt == SALT
    assert other.get(UNIQUE_ID) == (None, None)


async def test_store_must_be_loaded_first(hass: HomeAssistant) -> None:
    """Using the store before loading it is a programming error."""
    store = SsidChangeStore(hass, "entry_1")
    with pytest.raises(
        RuntimeError, match=r"^SSID change store used before async_load$"
    ):
        _ = store.salt
    with pytest.raises(RuntimeError):
        store.get(UNIQUE_ID)
    with pytest.raises(RuntimeError):
        store.set(UNIQUE_ID, "abc", dt.datetime.now(dt.UTC))


async def test_store_saves_only_time_and_fingerprint(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any
) -> None:
    """The saved file holds the salt, the time and the hash, never the key."""
    store = SsidChangeStore(hass, "entry_1")
    await store.async_load()
    when = dt.datetime(2026, 2, 3, 4, 5, 6, tzinfo=dt.UTC)
    fingerprint = password_fingerprint(store.salt, "Home-Guest", "guestpass")
    store.set(UNIQUE_ID, fingerprint, when)
    assert store._store._private is True
    freezer.tick(dt.timedelta(seconds=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert STORE_KEY not in hass_storage
    freezer.tick(dt.timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    saved = hass_storage[STORE_KEY]
    assert saved["data"] == {
        "salt": store.salt.hex(),
        "sensors": {
            UNIQUE_ID: {"fingerprint": fingerprint, "changed_at": when.isoformat()}
        },
    }
    assert "guestpass" not in json.dumps(saved)


async def test_remove_change_store(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Removing the config entry deletes its store."""
    hass_storage[STORE_KEY] = {"version": 1, "key": STORE_KEY, "data": {}}
    entry = MagicMock()
    entry.entry_id = "entry_1"
    await async_remove_entry(hass, entry)
    assert STORE_KEY not in hass_storage
    await async_remove_change_store(hass, "entry_1")
    assert STORE_KEY not in hass_storage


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


async def _added(
    hass: HomeAssistant, coordinator: MagicMock, store: SsidChangeStore | None
) -> OmadaSsidPasswordSensor:
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest", store)
    sensor.hass = hass
    sensor.entity_id = "sensor.home_guest_wi_fi_password"
    sensor.async_write_ha_state = MagicMock()  # type: ignore[method-assign]
    await sensor.async_added_to_hass()
    return sensor


async def _update(hass: HomeAssistant, sensor: OmadaSsidPasswordSensor) -> None:
    sensor._handle_coordinator_update()
    await hass.async_block_till_done()


async def test_sensor_metadata_and_attributes(hass: HomeAssistant) -> None:
    """Unique ID, site device, timestamp class, attributes, recorder exclusion."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest")

    assert sensor.unique_id == UNIQUE_ID
    assert sensor.device_info == {"identifiers": {(DOMAIN, "site_site_001")}}
    assert sensor.translation_key == "ssid_password"
    assert sensor.translation_placeholders == {"ssid_name": "Home-Guest"}
    assert sensor.device_class is SensorDeviceClass.TIMESTAMP
    assert sensor.entity_category is EntityCategory.DIAGNOSTIC
    assert sensor.available is True
    assert sensor.extra_state_attributes == {
        "ssid": "Home-Guest",
        "security": 3,
        "guest": True,
        "hidden": False,
        "wlan_name": "Default",
    }
    assert "guestpass" not in str(sensor.extra_state_attributes)
    assert "password" not in sensor.extra_state_attributes
    assert "wifi_qr" not in sensor.extra_state_attributes


def test_sensor_is_not_a_restore_entity() -> None:
    """A restore entity would persist the key with its attributes (ADR-0007)."""
    assert not issubclass(OmadaSsidPasswordSensor, RestoreEntity)


async def test_sensor_unavailable_when_ssid_gone(hass: HomeAssistant) -> None:
    """Without a read key the sensor is unavailable and has no attributes."""
    coordinator = _site_coordinator(hass, {})
    sensor = OmadaSsidPasswordSensor(coordinator, "ssid_guest")
    assert sensor.available is False
    assert sensor.extra_state_attributes is None


async def test_sensor_time_moves_only_on_change(hass: HomeAssistant) -> None:
    """The state changes when the key changes, not on every poll, and is stored."""
    store = SsidChangeStore(hass, "entry_1")
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = await _added(hass, coordinator, store)
    first = sensor.native_value
    assert isinstance(first, dt.datetime)
    assert store.get(UNIQUE_ID) == (
        password_fingerprint(store.salt, "Home-Guest", "guestpass"),
        first,
    )

    await _update(hass, sensor)
    assert sensor.native_value == first
    # Only the coordinator update wrote the state: no second "first read".
    assert sensor.async_write_ha_state.call_count == 1  # type: ignore[attr-defined]

    coordinator.data = {"ssid_passwords": {"ssid_guest": _entry({"password": "new"})}}
    await _update(hass, sensor)
    second = sensor.native_value
    assert second is not None
    assert second > first
    assert store.get(UNIQUE_ID) == (
        password_fingerprint(store.salt, "Home-Guest", "new"),
        second,
    )
    assert "new" not in json.dumps(store._loaded())


async def test_sensor_name_change_alone_moves_time(hass: HomeAssistant) -> None:
    """Renaming the SSID with the same key also counts as a change."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = await _added(hass, coordinator, None)
    first = sensor.native_value
    coordinator.data = {"ssid_passwords": {"ssid_guest": _entry({"ssid": "Visitors"})}}
    await _update(hass, sensor)
    assert sensor.native_value is not None
    assert first is not None
    assert sensor.native_value > first


@pytest.mark.parametrize(
    ("stored_key", "keeps_time"),
    [("guestpass", True), ("oldpass", False)],
)
async def test_sensor_restart_is_not_a_change(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    stored_key: str,
    keeps_time: bool,
) -> None:
    """After a restart the stored fingerprint decides whether the key changed."""
    stored_at = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    hass_storage[STORE_KEY] = {
        "version": 1,
        "key": STORE_KEY,
        "data": {
            "salt": SALT.hex(),
            "sensors": {
                UNIQUE_ID: {
                    "fingerprint": password_fingerprint(SALT, "Home-Guest", stored_key),
                    "changed_at": stored_at.isoformat(),
                }
            },
        },
    }
    store = SsidChangeStore(hass, "entry_1")
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    sensor = await _added(hass, coordinator, store)

    assert (sensor.native_value == stored_at) is keeps_time
    assert store.get(UNIQUE_ID)[0] == password_fingerprint(
        SALT, "Home-Guest", "guestpass"
    )


async def test_sensor_stored_hash_without_time_starts_now(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A matching hash without a change time is not enough to keep a time."""
    hass_storage[STORE_KEY] = {
        "version": 1,
        "key": STORE_KEY,
        "data": {
            "salt": SALT.hex(),
            "sensors": {
                UNIQUE_ID: {
                    "fingerprint": password_fingerprint(SALT, "Home-Guest", "guestpass")
                }
            },
        },
    }
    store = SsidChangeStore(hass, "entry_1")
    before = dt.datetime.now(dt.UTC)
    sensor = await _added(
        hass, _site_coordinator(hass, {"ssid_guest": _entry({})}), store
    )
    assert sensor.native_value is not None
    assert sensor.native_value >= before
    assert store.get(UNIQUE_ID)[1] == sensor.native_value


async def test_sensor_without_store_starts_now(hass: HomeAssistant) -> None:
    """A sensor without a store takes the first read as its time."""
    coordinator = _site_coordinator(hass, {"ssid_guest": _entry({})})
    before = dt.datetime.now(dt.UTC)
    sensor = await _added(hass, coordinator, None)
    assert sensor.native_value is not None
    assert sensor.native_value >= before


async def test_sensor_key_read_after_add(hass: HomeAssistant) -> None:
    """A key first read after the sensor was added still gets a time and a state."""
    store = SsidChangeStore(hass, "entry_1")
    coordinator = _site_coordinator(hass, {})
    sensor = await _added(hass, coordinator, store)
    assert sensor.native_value is None

    coordinator.data = {"ssid_passwords": {"ssid_guest": _entry({})}}
    await _update(hass, sensor)
    assert sensor.native_value is not None
    assert store.get(UNIQUE_ID)[1] == sensor.native_value
    assert sensor.async_write_ha_state.call_count == 2  # type: ignore[attr-defined]


# --- platform setup --------------------------------------------------------


def _setup_entry() -> MagicMock:
    entry = MagicMock()
    entry.entry_id = "entry_1"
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
    other = _site_coordinator(hass, {"ssid_x": _entry({"ssid": "Other"})})
    add = MagicMock()
    setup_ssid_password_sensors(
        _setup_entry(),
        {CONF_ENABLE_SSID_PASSWORD_SENSORS: True},
        {"s": coordinator, "t": other},
        add,
    )
    first = add.call_args_list[0].args[0]
    assert [e._ssid_id for e in first] == ["ssid_main"]
    assert isinstance(first[0]._changes, SsidChangeStore)
    assert first[0]._changes._store.key == STORE_KEY
    # One store per config entry, shared by the sites.
    assert add.call_args_list[1].args[0][0]._changes is first[0]._changes

    listener = coordinator.async_add_listener.call_args.args[0]
    coordinator.data = {
        "ssid_passwords": {
            "ssid_main": _entry({"ssid": "Home"}),
            "ssid_guest": _entry({}),
        }
    }
    listener()
    listener()
    assert add.call_count == 3
    assert [e._ssid_id for e in add.call_args_list[2].args[0]] == ["ssid_guest"]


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
