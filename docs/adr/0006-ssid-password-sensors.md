# ADR-0006: Opt-in SSID password sensors

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

Users want to know an SSID's pre-shared key in Home Assistant (a guest Wi-Fi
QR card, a notification when the key is rotated) without copying it by hand
from the controller
([#250](https://github.com/bullitt186/ha-omada-open-api/issues/250)). The
Omada Open API SSID list endpoint
(`GET /openapi/v1/{omadacId}/sites/{siteId}/wireless-network/wlans/{wlanId}/ssids`)
does not return the key; the SSID detail endpoint
(`.../ssids/{ssidId}`, already wrapped by `OmadaApiClient.get_ssid_detail`)
returns it as `result.pskSetting.securityKey` (confirmed on a live
controller with EAP670 access points). Assumption, not confirmed: an Open API
client with viewer-only rights may not get the key; a failed read then only
leaves the sensors unavailable.

A pre-shared key is a secret. Home Assistant keeps entity attributes in the
state machine, where every user who can see the entity can read them, and the
recorder writes attributes to its database unless the entity excludes them.
`docs/SCOPE.md` says credentials are never logged or committed.

## Decision

We will add one diagnostic sensor per SSID on the site device, created only
when the new option `enable_ssid_password_sensors` (Site Entity Settings) is
on; it is off by default.

- The site coordinator reads each SSID's detail at most every
  `DEFAULT_SSID_PASSWORD_INTERVAL` (300 s), one request per SSID, and keeps
  the last key when a read fails. With the option off it sends no request.
- The sensor state is a timestamp: when the SSID name or key last changed.
  A short SHA-256 fingerprint of name and key is kept in the restore data so
  a restart is not reported as a change. The key itself is never in the
  state, never logged and never stored in restore data.
- The key and a Wi-Fi QR payload are attributes listed in
  `_unrecorded_attributes`, so the recorder does not store them.

## Consequences

- Users who opt in can build QR cards and change notifications from the
  sensor; users who do not are unaffected (no entity, no extra request).
- Anyone with access to the Home Assistant instance and the entity can read
  the key. The README says so next to the option.
- A key change made on the controller shows up within about 5 minutes plus
  one device scan interval.

## Alternatives considered

- **Key as the sensor state:** rejected; the state is recorded in history and
  the logbook, which would store the secret.
- **A text or button entity that reveals the key on demand:** adds a write
  path and a new platform for read-only data.
- **Read the key on every device poll:** one extra request per SSID each
  minute for data that rarely changes.
