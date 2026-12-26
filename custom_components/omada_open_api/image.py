"""Private on-demand Wi-Fi QR images for Omada SSIDs."""

from __future__ import annotations

from io import BytesIO
from typing import TYPE_CHECKING, Any

from homeassistant.components.image import ImageEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.util import dt as dt_util
import segno

from .const import CONF_ENABLE_SSID_PASSWORD_SENSORS, DOMAIN
from .ssid_password import wifi_qr

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from homeassistant.core import HomeAssistant
    from homeassistant.helpers.entity_platform import AddEntitiesCallback

    from .coordinator import OmadaSiteCoordinator
    from .types import OmadaConfigEntry


def wifi_qr_payload(ssid: Mapping[str, Any]) -> str | None:
    """Build a QR payload only for open and WPA-Personal networks."""
    name = ssid.get("ssid")
    if not isinstance(name, str) or not name:
        return None

    hidden = bool(ssid.get("hidden"))
    security = ssid.get("security")
    if isinstance(security, bool) or not isinstance(security, (int, str)):
        return None
    try:
        security = int(security)
    except ValueError:
        return None

    if security == 0:
        return wifi_qr(name, None, hidden)
    if security == 3:
        password = ssid.get("password")
        if isinstance(password, str) and password:
            return wifi_qr(name, password, hidden)
    # Do not turn WPA-Enterprise or another protected mode into an open QR.
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: OmadaConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one on-demand Wi-Fi QR image per supported SSID."""
    if not entry.options.get(CONF_ENABLE_SSID_PASSWORD_SENSORS, False):
        return

    for coordinator in entry.runtime_data.coordinators.values():
        listener = _make_listener(coordinator, async_add_entities)
        listener()
        entry.async_on_unload(coordinator.async_add_listener(listener))


def _make_listener(
    coordinator: OmadaSiteCoordinator,
    async_add_entities: AddEntitiesCallback,
) -> Callable[[], None]:
    """Return a listener that adds an image for each newly read SSID."""
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        passwords = (coordinator.data or {}).get("ssid_passwords", {})
        new = [
            OmadaSsidQrImage(coordinator, ssid_id)
            for ssid_id in passwords
            if ssid_id not in known
        ]
        known.update(passwords)
        if new:
            async_add_entities(new)

    return _add_new


class OmadaSsidQrImage(ImageEntity):
    """Render a Wi-Fi QR image on demand without publishing its payload."""

    _attr_content_type = "image/png"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_translation_key = "ssid_wifi_qr"

    def __init__(self, coordinator: OmadaSiteCoordinator, ssid_id: str) -> None:
        """Initialize the image for one SSID."""
        super().__init__(coordinator.hass)
        self.coordinator = coordinator
        self._ssid_id = ssid_id
        self._site_device_id = f"site_{coordinator.entry_site_id}"
        ssid = self._ssid
        self._attr_translation_placeholders = {"ssid_name": ssid.get("ssid") or ssid_id}
        self._attr_unique_id = (
            f"omada_open_api_{coordinator.entry_site_id}_ssid_{ssid_id}_wifi_qr"
        )
        self._attr_image_last_updated = dt_util.utcnow()
        self._unsub_coordinator: Callable[[], None] | None = None

    @property
    def _ssid(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        result: dict[str, Any] = data.get("ssid_passwords", {}).get(self._ssid_id, {})
        return result

    @property
    def device_info(self) -> DeviceInfo:
        """Link the image to the site device."""
        return DeviceInfo(identifiers={(DOMAIN, self._site_device_id)})

    @property
    def available(self) -> bool:
        """Only make a supported, successfully read SSID available."""
        return (
            self.coordinator.last_update_success
            and wifi_qr_payload(self._ssid) is not None
        )

    def image(self) -> bytes | None:
        """Return a PNG encoded in memory; never place the QR payload in state."""
        payload = wifi_qr_payload(self._ssid)
        if payload is None:
            return None
        output = BytesIO()
        segno.make(payload, error="M").save(output, kind="png", scale=5, border=4)
        return output.getvalue()

    async def async_added_to_hass(self) -> None:
        """Refresh the image cache when the coordinator receives new data."""
        await super().async_added_to_hass()
        self._unsub_coordinator = self.coordinator.async_add_listener(
            self._handle_coordinator_update
        )

    async def async_will_remove_from_hass(self) -> None:
        """Unsubscribe from coordinator updates."""
        if self._unsub_coordinator is not None:
            self._unsub_coordinator()
            self._unsub_coordinator = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._cached_image = None
        self._attr_image_last_updated = dt_util.utcnow()
        self.__dict__.pop("image_last_updated", None)
        self.async_write_ha_state()
