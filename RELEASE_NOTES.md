## What's Changed in v1.13.0b4

> **Beta release:** HACS offers this version only when beta versions are
> enabled for this repository. Please report problems before the stable
> release.

New since b3: the WLAN optimization button belongs to the Site device.

The 1.13.0 betas add actions to track, untrack and rename clients, sensors for
the channel, channel width and TX power of each access point radio, and the
gateway ACL rule switches. They fix slow setup and polling on sites
with a long client history, and blocked clients on controllers that use the
v1 clients endpoint.

### New

- **Track and untrack clients from an action** (#245).
  `omada_open_api.track_clients` and `omada_open_api.untrack_clients` change
  the tracked clients without the options flow, for example from an
  automation; you can also track all currently connected clients. The entry
  reloads afterwards, as after saving the options.
- **Rename a client on the controller** (#246).
  `omada_open_api.rename_client` sets a client's name on the controller. A
  name you gave the device in Home Assistant keeps precedence.
- **Radio channel, channel width and TX power** (#255). Per access
  point and band (2.4, 5, 5-2 and 6 GHz). The sensors are disabled by default
  and follow the *Radio utilization sensors* option; they need no additional
  controller requests.
- **Gateway ACL rule switches** (#145). Turn individual gateway ACL rules on
  and off from Home Assistant. The switches are off by default: enable
  **Options → Gateway Entity Settings → Gateway ACL rule switches**. They need
  API credentials with write access. Thanks to @Ayuus (#188) and @Bjoern3003
  (#226).

### Fixes

- **WLAN optimization button** (#280, new in b4). The button now belongs to the
  Site device, next to the *WLAN optimization running* sensor, instead of no
  device. It keeps its entity ID and history. Its default name changes from
  "Home WLAN optimization" to "Home - Site WLAN optimization"; a name you set
  yourself stays. Thanks to @nareso for the report.
- **Setup on sites with a long client history** (#256). Setup and
  the client selection in the options no longer hang when the controller
  remembers thousands of past clients: after 30 seconds, only the online
  clients are offered. Thanks to @MatthewDriver for the report and
  measurements.
- **Client polling on sites with a long client history** (#263).
  After the first update, tracked clients are read from the online and blocked
  clients only, not from the whole client history on every poll. A tracked
  client that went offline keeps its last known data and shows as offline.
- **Blocked clients on controllers with the v1 clients endpoint** (#247),
  for example Omada Software Controller 5.15. A blocked client keeps
  its *Network access* switch, also after a restart, so you can unblock it
  from Home Assistant. Blocks and unblocks made in the Omada app now show in
  Home Assistant. Thanks to @ot316 (#244, #264).
- **Clearer error when an ACL switch cannot change a rule** (#236). The
  message names the controller's reason, for example its error code.
- **WAN internet sensor** (#217). The sensor turns off when the gateway's
  online detection reports the port offline, for example behind an ISP router
  whose own line is down. Thanks to @DevLn.
- **Home Assistant 2026.12** (#223). No more device metadata deprecation
  warnings for Omada devices and tracked clients. Thanks to @hmmbob.

### Upgrade notes

- The setup and options dialogs were changed internally since b3 (#271). They
  should look and work as before; please report anything that does not.
- **Home Assistant 2026.10 or newer is required.** The integration has needed
  it since 1.12.1; HACS now states it. On older releases, update Home
  Assistant first.
- New sensors and switches stay disabled or off until you enable them.
- If setup or polling is slow on a site with many past clients, lowering
  **History Data Retention → Connected Client** on the controller also helps
  (see TROUBLESHOOTING.md).

### Full changelog

[CHANGELOG.md](https://github.com/bullitt186/ha-omada-open-api/blob/v1.13.0b4/CHANGELOG.md)
· [Compare v1.13.0b3...v1.13.0b4](https://github.com/bullitt186/ha-omada-open-api/compare/v1.13.0b3...v1.13.0b4)
