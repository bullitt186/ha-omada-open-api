## What's Changed in v1.13.0b5

> **Beta release:** HACS offers this version only when beta versions are
> enabled for this repository. Please report problems before the stable
> release.

New since b4: the token refresh also works on controllers that accept only
JSON for it, seen on Omada 6.4.0.53 RC; the *WLAN optimization running* sensor
works; and trackers of wireless clients show the Wi-Fi link rates.

The 1.13.0 betas add actions to track, untrack and rename clients, sensors for
the channel, channel width and TX power of each access point radio, and
switches for gateway ACL rules. They fix slow setup and polling on sites
with a long client history, and blocked clients on controllers that use the
v1 clients endpoint.

### Thank you

- @nareso reported the refused token refresh (#292) and the WLAN optimization
  button without a device (#280), confirmed the button fix in b4 on
  controller 6.4.0.53 RC, and found why the *WLAN optimization running* sensor
  was unavailable.
- @matanmesika built the Wi-Fi link rates on client trackers (#273).
- @Ayuus (#188) and @Bjoern3003 (#226) built the gateway ACL rule switches.
  @Ayuus tested them on a hardware controller, and again in b4 (#145).
- @ot316 fixed blocked clients on v1 controllers (#244, #264).
- @MatthewDriver reported and measured the slow setup with a long client
  history (#256).
- @DevLn reported the WAN internet sensor (#217), and @hmmbob the Home
  Assistant 2026.12 deprecation warnings (#223).

### What's new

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
- **Wi-Fi link rates on client trackers** (#272, new in b5). Trackers of
  wireless clients have the attributes `tx_rate` and `rx_rate` in Mbit/s, for
  example for dashboard cards. A rate the controller does not report is left
  out. On automatically discovered trackers they follow the Wi-Fi signal
  option. No additional controller requests.
- **Gateway ACL rule switches** (#145). Turn individual gateway ACL rules on
  and off from Home Assistant. The switches are off by default: enable
  **Options → Gateway Entity Settings → Gateway ACL rule switches**. They need
  API credentials with write access. The custom gateway ACL mode is built to
  the API specification but not tested on hardware. Feedback is welcome.

### Fixes

- **Token refresh on controllers that accept only JSON** (#292, new in b5).
  These controllers refused every refresh, and the integration logged in
  again each time. When the controller says that it does not support the
  form-encoded request, the integration now sends it as JSON. Other
  controllers are served as before. This is tested against a simulated
  controller only; if you run 6.4, please tell us whether it works for you.
- **WLAN optimization running sensor** (#280, new in b5). The sensor was
  always unavailable, because the integration asked for the status at an
  address controllers do not know. It now shows whether an optimization is
  running.
- **WLAN optimization button** (#280, since b4). The button now belongs to the
  Site device, next to the *WLAN optimization running* sensor, instead of no
  device. It keeps its entity ID and history. Its default name changes from
  "Home WLAN optimization" to "Home - Site WLAN optimization"; a name you set
  yourself stays.
- **Setup on sites with a long client history** (#256). Setup and
  the client selection in the options no longer hang when the controller
  remembers thousands of past clients: after 30 seconds, only the online
  clients are offered.
- **Client polling on sites with a long client history** (#263).
  After the first update, tracked clients are read from the online and blocked
  clients only, not from the whole client history on every poll. A tracked
  client that went offline keeps its last known data and shows as offline.
- **Blocked clients on controllers with the v1 clients endpoint** (#247),
  for example Omada Software Controller 5.15. A blocked client keeps
  its *Network access* switch, also after a restart, so you can unblock it
  from Home Assistant. Blocks and unblocks made in the Omada app now show in
  Home Assistant.
- **Clearer error when an ACL switch cannot change a rule** (#236). The
  message names the controller's reason, for example its error code.
- **WAN internet sensor** (#217). The sensor turns off when the gateway's
  online detection reports the port offline, for example behind an ISP router
  whose own line is down.
- **Home Assistant 2026.12** (#223). No more device metadata deprecation
  warnings for Omada devices and tracked clients.

### Under the hood

- The setup and options dialogs use Home Assistant's current form library
  (#271, since b4). They should look and work as before.
- Contributors can try a change against a mock controller in a throwaway Home
  Assistant (#281).
- The project's direction is written down: a reliable core before more
  features (ADR-0007).

### Upgrade notes

- **Home Assistant 2026.10 or newer is required.** The integration has needed
  it since 1.12.1; HACS now states it. On older releases, update Home
  Assistant first.
- New sensors and switches stay disabled or off until you enable them.
- If setup or polling is slow on a site with many past clients, lowering
  **History Data Retention → Connected Client** on the controller also helps
  (see TROUBLESHOOTING.md).

### Full changelog

[CHANGELOG.md](https://github.com/bullitt186/ha-omada-open-api/blob/v1.13.0b5/CHANGELOG.md)
· [Compare v1.13.0b4...v1.13.0b5](https://github.com/bullitt186/ha-omada-open-api/compare/v1.13.0b4...v1.13.0b5)
