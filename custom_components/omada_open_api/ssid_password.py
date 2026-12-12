"""SSID password sensors (opt-in).

One sensor per SSID on the site device. Its state is the time the SSID name or
pre-shared key last changed, so an automation can trigger on a change. The key
and a standard Wi-Fi QR payload are attributes that the recorder never stores.
The site coordinator reads the keys from the SSID detail endpoint (the SSID list
endpoint omits them); see ``OmadaSiteCoordinator._maybe_refresh_ssid_passwords``.

The key is held in memory only (ADR-0006): the sensor does not restore its
state, so neither the key nor the QR payload is written to
``.storage/core.restore_state`` or into a backup. To tell a restart from a
change, a private store keeps per sensor only the change time and a salted
PBKDF2 fingerprint of name and key.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
from typing import TYPE_CHECKING, Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_ENABLE_SSID_PASSWORD_SENSORS, DOMAIN
from .coordinator import OmadaSiteCoordinator
from .entity import OmadaEntity

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    import datetime as dt

    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .types import OmadaConfigEntry

_QR_SPECIAL = ("\\", ";", ",", ":", '"')

_STORE_VERSION = 1
_STORE_SAVE_DELAY = 10
# PBKDF2 rounds for the fingerprint: slow enough that a copied store does not
# make guessing a weak key cheap, computed in the executor and only when the
# name or key changes.
FINGERPRINT_ROUNDS = 100_000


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


def password_fingerprint(salt: bytes, ssid: str | None, password: str | None) -> str:
    """Return a salted PBKDF2 hash of name and key that detects a change."""
    raw = f"{ssid or ''}\x00{password or ''}".encode()
    return hashlib.pbkdf2_hmac("sha256", raw, salt, FINGERPRINT_ROUNDS).hex()


def _store_key(entry_id: str) -> str:
    return f"{DOMAIN}.ssid_password_changes.{entry_id}"


class SsidChangeStore:
    """Change time and salted fingerprint per sensor; never the key itself."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        """Initialize the private store of one config entry."""
        self._store: Store[dict[str, Any]] = Store(
            hass, _STORE_VERSION, _store_key(entry_id), private=True
        )
        self._data: dict[str, Any] | None = None
        self._lock = asyncio.Lock()

    async def async_load(self) -> None:
        """Load the store once; a missing or broken one starts empty."""
        async with self._lock:
            if self._data is not None:
                return
            loaded = await self._store.async_load()
            data = loaded if isinstance(loaded, dict) else {}
            salt = data.get("salt")
            sensors = data.get("sensors")
            if not isinstance(salt, str) or len(salt) != 32:
                salt, sensors = secrets.token_hex(16), {}
            self._data = {
                "salt": salt,
                "sensors": dict(sensors) if isinstance(sensors, dict) else {},
            }

    async def async_remove(self) -> None:
        """Delete the stored file."""
        await self._store.async_remove()

    def _loaded(self) -> dict[str, Any]:
        if self._data is None:
            msg = "SSID change store used before async_load"
            raise RuntimeError(msg)
        return self._data

    @property
    def salt(self) -> bytes:
        """Return the salt of this store (load it first)."""
        return bytes.fromhex(self._loaded()["salt"])

    def get(self, unique_id: str) -> tuple[str | None, dt.datetime | None]:
        """Return the stored fingerprint and change time of a sensor."""
        record = self._loaded()["sensors"].get(unique_id)
        if not isinstance(record, dict):
            return None, None
        raw = record.get("changed_at")
        changed_at = dt_util.parse_datetime(raw) if isinstance(raw, str) else None
        return record.get("fingerprint"), changed_at

    def set(self, unique_id: str, fingerprint: str, changed_at: dt.datetime) -> None:
        """Remember a sensor's fingerprint and change time."""
        self._loaded()["sensors"][unique_id] = {
            "fingerprint": fingerprint,
            "changed_at": changed_at.isoformat(),
        }
        self._store.async_delay_save(lambda: self._data or {}, _STORE_SAVE_DELAY)


async def async_remove_change_store(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the store of a config entry that is being removed."""
    await SsidChangeStore(hass, entry_id).async_remove()


def setup_ssid_password_sensors(
    entry: OmadaConfigEntry,
    options: Mapping[str, Any],
    coordinators: dict[str, OmadaSiteCoordinator],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a sensor for every SSID whose key the coordinators have read."""
    if not options.get(CONF_ENABLE_SSID_PASSWORD_SENSORS, False):
        return
    changes: SsidChangeStore | None = None
    for coordinator in coordinators.values():
        if changes is None:
            changes = SsidChangeStore(coordinator.hass, entry.entry_id)
        listener = _make_listener(coordinator, async_add_entities, changes)
        listener()
        entry.async_on_unload(coordinator.async_add_listener(listener))


def _make_listener(
    coordinator: OmadaSiteCoordinator,
    async_add_entities: AddEntitiesCallback,
    changes: SsidChangeStore,
) -> Callable[[], None]:
    """Return a listener that adds a sensor for each newly read SSID."""
    known: set[str] = set()

    @callback
    def _async_add_new() -> None:
        passwords = (coordinator.data or {}).get("ssid_passwords", {})
        new = [
            OmadaSsidPasswordSensor(coordinator, ssid_id, changes)
            for ssid_id in passwords
            if ssid_id not in known
        ]
        known.update(passwords)
        if new:
            async_add_entities(new)

    return _async_add_new


class OmadaSsidPasswordSensor(OmadaEntity[OmadaSiteCoordinator], SensorEntity):
    """Time the SSID name or key last changed; key and QR as attributes.

    Not a restore entity on purpose: Home Assistant would persist the whole
    state, attributes included, so the key would end up on disk.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "ssid_password"
    _unrecorded_attributes = frozenset({"password", "wifi_qr"})

    def __init__(
        self,
        coordinator: OmadaSiteCoordinator,
        ssid_id: str,
        changes: SsidChangeStore | None = None,
    ) -> None:
        """Initialize the sensor for one SSID of the coordinator's site."""
        super().__init__(coordinator)
        self._ssid_id = ssid_id
        self._changes = changes
        self._site_device_id = f"site_{coordinator.entry_site_id}"
        name = self._ssid.get("ssid") or ssid_id
        self._attr_translation_placeholders = {"ssid_name": name}
        self._attr_unique_id = (
            f"omada_open_api_{coordinator.entry_site_id}_ssid_{ssid_id}_password"
        )
        self._seen: tuple[str | None, str | None] | None = None
        self._changed_at: dt.datetime | None = None

    @property
    def _ssid(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        result: dict[str, Any] = data.get("ssid_passwords", {}).get(self._ssid_id, {})
        return result

    def _current(self) -> tuple[str | None, str | None] | None:
        ssid = self._ssid
        return (ssid.get("ssid"), ssid.get("password")) if ssid else None

    @property
    def device_info(self) -> DeviceInfo:
        """Link the sensor to the site device, like the SSID switches."""
        return DeviceInfo(identifiers={(DOMAIN, self._site_device_id)})

    async def async_added_to_hass(self) -> None:
        """Take the change time from the store unless the key changed meanwhile."""
        await super().async_added_to_hass()
        if self._changes is not None:
            await self._changes.async_load()
        current = self._current()
        if current is not None:
            self._seen = current
            await self._async_first_seen(current)

    async def _async_fingerprint(
        self, changes: SsidChangeStore, current: tuple[str | None, str | None]
    ) -> str:
        return await self.hass.async_add_executor_job(
            password_fingerprint, changes.salt, *current
        )

    async def _async_first_seen(self, current: tuple[str | None, str | None]) -> None:
        """Keep the stored time when name and key match the stored fingerprint."""
        if self._changes is None:
            self._changed_at = dt_util.utcnow()
            return
        fingerprint = await self._async_fingerprint(self._changes, current)
        stored, changed_at = self._changes.get(str(self.unique_id))
        if stored == fingerprint and changed_at is not None:
            self._changed_at = changed_at
            return
        self._changed_at = dt_util.utcnow()
        self._changes.set(str(self.unique_id), fingerprint, self._changed_at)

    async def _async_store_change(
        self, current: tuple[str | None, str | None], changed_at: dt.datetime
    ) -> None:
        if self._changes is None:
            return
        fingerprint = await self._async_fingerprint(self._changes, current)
        self._changes.set(str(self.unique_id), fingerprint, changed_at)

    async def _async_late_first_seen(
        self, current: tuple[str | None, str | None]
    ) -> None:
        await self._async_first_seen(current)
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        current = self._current()
        if current is not None and current != self._seen:
            if self._seen is None:
                # The key was first read after the sensor was added.
                self.hass.async_create_task(self._async_late_first_seen(current))
            else:
                self._changed_at = dt_util.utcnow()
                self.hass.async_create_task(
                    self._async_store_change(current, self._changed_at)
                )
            self._seen = current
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
