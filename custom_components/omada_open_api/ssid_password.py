"""SSID password sensors (opt-in).

One sensor per SSID on the site device. Its state is the time the SSID name or
pre-shared key last changed, so an automation can trigger on a change. The key
and a standard Wi-Fi QR payload are attributes that the recorder never stores.
The site coordinator reads the keys from the SSID detail endpoint (the SSID list
endpoint omits them); see ``OmadaSiteCoordinator._maybe_refresh_ssid_passwords``.
"""

from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
import hashlib
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorExtraStoredData,
)
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.util import dt as dt_util

from .const import CONF_ENABLE_SSID_PASSWORD_SENSORS, DOMAIN
from .coordinator import OmadaSiteCoordinator
from .entity import OmadaEntity

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .types import OmadaConfigEntry

_QR_SPECIAL = ("\\", ";", ",", ":", '"')


def wifi_qr(ssid: str, password: str | None, hidden: bool = False) -> str:
    r"""Return the Wi-Fi QR payload (``WIFI:T:WPA;S:<ssid>;P:<key>;;``).

    Format from the ZXing "Wi-Fi network config" barcode content spec, which
    phone cameras read: ``\\ ; , : "`` are escaped with a backslash, an open
    network uses ``T:nopass`` and a hidden one adds ``H:true``.
    """

    def esc(value: str) -> str:
        for char in _QR_SPECIAL:
            value = value.replace(char, "\\" + char)
        return value

    if password:
        payload = f"WIFI:T:WPA;S:{esc(ssid)};P:{esc(password)};"
    else:
        payload = f"WIFI:T:nopass;S:{esc(ssid)};"
    if hidden:
        payload += "H:true;"
    return payload + ";"


def password_fingerprint(ssid: str | None, password: str | None) -> str:
    """Return a short hash that detects a change across restarts."""
    raw = f"{ssid or ''}\x00{password or ''}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


@dataclass
class _SsidPasswordExtraData(SensorExtraStoredData):
    """Sensor value plus a fingerprint of the last seen name and key."""

    fingerprint: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """Return the stored data."""
        return {**super().as_dict(), "fingerprint": self.fingerprint}


def setup_ssid_password_sensors(
    entry: OmadaConfigEntry,
    options: Mapping[str, Any],
    coordinators: dict[str, OmadaSiteCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a sensor for every SSID whose key the coordinators have read."""
    if not options.get(CONF_ENABLE_SSID_PASSWORD_SENSORS, False):
        return
    for coordinator in coordinators.values():
        listener = _make_listener(coordinator, async_add_entities)
        listener()
        entry.async_on_unload(coordinator.async_add_listener(listener))


def _make_listener(
    coordinator: OmadaSiteCoordinator, async_add_entities: AddEntitiesCallback
) -> Callable[[], None]:
    """Return a listener that adds a sensor for each newly read SSID."""
    known: set[str] = set()

    @callback
    def _async_add_new() -> None:
        passwords = (coordinator.data or {}).get("ssid_passwords", {})
        new = [
            OmadaSsidPasswordSensor(coordinator, ssid_id)
            for ssid_id in passwords
            if ssid_id not in known
        ]
        known.update(passwords)
        if new:
            async_add_entities(new)

    return _async_add_new


class OmadaSsidPasswordSensor(OmadaEntity[OmadaSiteCoordinator], RestoreSensor):
    """Time the SSID name or key last changed; key and QR as attributes."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "ssid_password"
    _unrecorded_attributes = frozenset({"password", "wifi_qr"})

    def __init__(self, coordinator: OmadaSiteCoordinator, ssid_id: str) -> None:
        """Initialize the sensor for one SSID of the coordinator's site."""
        super().__init__(coordinator)
        self._ssid_id = ssid_id
        self._site_device_id = f"site_{coordinator.entry_site_id}"
        name = self._ssid.get("ssid") or ssid_id
        self._attr_translation_placeholders = {"ssid_name": name}
        self._attr_unique_id = (
            f"omada_open_api_{coordinator.entry_site_id}_ssid_{ssid_id}_password"
        )
        self._fingerprint: str | None = None
        self._changed_at: dt.datetime | None = None

    @property
    def _ssid(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        result: dict[str, Any] = data.get("ssid_passwords", {}).get(self._ssid_id, {})
        return result

    @property
    def device_info(self) -> DeviceInfo:
        """Link the sensor to the site device, like the SSID switches."""
        return DeviceInfo(identifiers={(DOMAIN, self._site_device_id)})

    async def async_added_to_hass(self) -> None:
        """Restore the change time and fingerprint, then compare."""
        await super().async_added_to_hass()
        last = await self.async_get_last_sensor_data()
        if last is not None and isinstance(last.native_value, dt.datetime):
            self._changed_at = last.native_value
        extra = await self.async_get_last_extra_data()
        if extra is not None:
            self._fingerprint = extra.as_dict().get("fingerprint")
        self._check_change()

    @property
    def extra_restore_state_data(self) -> _SsidPasswordExtraData:
        """Store the fingerprint so a restart is not taken for a change."""
        return _SsidPasswordExtraData(
            self.native_value, self.native_unit_of_measurement, self._fingerprint
        )

    def _check_change(self) -> None:
        ssid = self._ssid
        if not ssid:
            return
        fingerprint = password_fingerprint(ssid.get("ssid"), ssid.get("password"))
        if fingerprint == self._fingerprint and self._changed_at is not None:
            return
        if self._fingerprint is not None or self._changed_at is None:
            self._changed_at = dt_util.utcnow()
        self._fingerprint = fingerprint

    @callback
    def _handle_coordinator_update(self) -> None:
        self._check_change()
        super()._handle_coordinator_update()

    @property
    def available(self) -> bool:
        """Return False once the SSID is gone or its key was never read."""
        return super().available and bool(self._ssid)

    @property
    def native_value(self) -> dt.datetime | None:
        """Return when the SSID name or key last changed."""
        return self._changed_at

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the SSID name, key and QR payload."""
        ssid = self._ssid
        if not ssid:
            return None
        return {
            "ssid": ssid.get("ssid"),
            "password": ssid.get("password"),
            "wifi_qr": wifi_qr(
                ssid.get("ssid") or "",
                ssid.get("password"),
                bool(ssid.get("hidden")),
            ),
            "security": ssid.get("security"),
            "guest": ssid.get("guest"),
            "hidden": ssid.get("hidden"),
            "wlan_name": ssid.get("wlan_name"),
        }
