# ADR-0008: Opt-in SSID password sensors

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

We will add one diagnostic timestamp sensor and one image entity per SSID on the site device, created only
when the new option `enable_ssid_password_sensors` (Site Entity Settings) is
on; it is off by default.

- The site coordinator reads each SSID's detail at most every
  `DEFAULT_SSID_PASSWORD_INTERVAL` (300 s), one request per SSID, and keeps
  the last key when a read fails. With the option off it sends no request.
- The sensor state is a timestamp: when the SSID name or key last changed.
  The key itself is never in the state and never logged.
- The key and Wi-Fi QR payload are not entity attributes. The image entity
  renders a supported QR only when a user requests it, so automation traces
  cannot capture the key from the triggering timestamp sensor.
- **Rule: the key and anything that contains it stay in memory only.** They
  must not reach a file in `.storage` or a backup. The sensor is therefore not
  a restore entity: Home Assistant persists the whole state of a restore
  entity, attributes included, in `.storage/core.restore_state`, which is part
  of every backup.
- To tell a restart from a change, a private store per config entry
  (`.storage/omada_open_api.ssid_password_changes.<entry_id>`, file mode 0600)
  keeps per sensor only the change time and a PBKDF2-SHA256 fingerprint of
  name and key (100,000 rounds, a random salt per store). It is computed in
  the executor, only when name or key change, and the store is deleted with
  the config entry.

## Consequences

- Users who opt in get a change timestamp and on-demand QR image; users who do
  not are unaffected (no entities, no extra request).
- Anyone with access to the Home Assistant instance who can view the QR image
  can use it to join that network. The README says so next to the option.
- A key change made on the controller shows up within about 5 minutes plus
  one device scan interval.
- After a restart the sensor shows its stored change time as soon as the first
  SSID read is done (it is part of the first site refresh); until then it is
  unavailable.
- The stored fingerprint is not the key, but whoever holds a copy of the store
  can test guesses against it; the salt and the PBKDF2 rounds make each guess
  slow, a long random key stays safe.

## Alternatives considered

- **Key as the sensor state:** rejected; the state is recorded in history and
  the logbook, which would store the secret.
- **A text or button entity that reveals the key on demand:** exposes the key
  in entity state or service responses, which automations can persist in traces.
- **Read the key on every device poll:** one extra request per SSID each
  minute for data that rarely changes.
- **Restore the sensor (`RestoreSensor`) and keep only a fingerprint in the
  extra restore data:** rejected in review of
  [#251](https://github.com/bullitt186/ha-omada-open-api/pull/251); the
  restored state still carries the key and the QR payload as attributes.
- **No stored fingerprint at all:** every restart would count as a key change
  and trigger change notifications.
