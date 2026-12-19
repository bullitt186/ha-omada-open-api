# TP-Link Omada Open API Integration for Home Assistant

<p align="center">
  <img src="assets/logo@2x.png" alt="TP-Link Omada Open API" width="256">
</p>

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=for-the-badge)](https://github.com/hacs/integration)
[![GitHub Release](https://img.shields.io/github/release/bullitt186/ha-omada-open-api.svg?style=for-the-badge)](https://github.com/bullitt186/ha-omada-open-api/releases)
[![License](https://img.shields.io/github/license/bullitt186/ha-omada-open-api.svg?style=for-the-badge)](LICENSE)

**Monitor and control your TP-Link Omada SDN infrastructure directly from Home Assistant.**

[![My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=omada_open_api)

---

## Disclaimer

> This integration is under active development and has been heavily developed with AI assistance. The maintainer cannot guarantee long-term support. Use at your own risk and always test in a non-production environment first. Contributions and feedback are welcome!

---

## Table of Contents

- [About](#about)
- [Features](#features)
- [Installation](#installation)
- [Configuration](#configuration)
- [Entities](#entities)
- [Actions](#actions)
- [Automation Examples](#automation-examples)
- [Use Cases](#use-cases)
- [Options](#options)
- [Supported Devices](#supported-devices)
- [Known Limitations](#known-limitations)
- [Removing the Integration](#removing-the-integration)
- [Getting Help & Contributing](#getting-help--contributing)
- [License](#license)

---

## About

Connects to your **TP-Link Omada SDN** controller (cloud or local) through the **Omada Open API** and exposes your infrastructure, clients, and security data as Home Assistant entities — monitoring, control, and automation triggers included. See [Features](#features) for the full breakdown.

Cloud and traditional local controllers use **OAuth 2.0 Client Credentials**
with automatic token refresh. Fusion gateways use their local web-interface
username and password instead.

---

## Features

Not every feature works on every setup — some need specific hardware:

| Feature | Platform(s) | Requires |
|---|---|---|
| Device status, CPU/memory, uptime, IP, daily traffic, firmware update/install | Sensor, Binary Sensor, Device Tracker, Button, Update | Any AP, switch, or gateway (install needs write access) |
| Wired client count, uplink device/port, link speed | Sensor | Device with confirmed wired ports (gateways always qualify) |
| Wireless client count, per-band stats, radio utilization, AP LED, SSID and radio-band controls | Sensor, Switch | Access Point (per-band sensors disabled by default; controls need write access) |
| Temperature, public IP, WAN rate/total/latency/loss, WAN status | Sensor, Binary Sensor | Gateway |
| VPN tunnel and peer/client connection status | Binary Sensor, Sensor | Gateway with site-to-site, VPN server, or VPN client tunnels; can be disabled in Options |
| WAN speed test | Button, Binary Sensor, Sensor | Fusion gateway with a WAN port; can be disabled in Options |
| Gateway ACL rule enable/disable | Switch | Gateway ACL rules (opt-in in Options; needs write access) |
| Application (DPI) traffic | Sensor | Gateway with DPI enabled, plus clients/apps selected in Options |
| PoE budget/used/remaining, per-port power & switch | Sensor, Switch | PoE-capable switch (switch needs write access) |
| Site totals (clients, guest clients, PoE consumption) | Sensor | Any selected site |
| Site-wide SSID/LED controls and WLAN optimization | Switch, Button, Binary Sensor | Any site (controls need write access) |
| Threat heatmap (rolling hourly/daily/weekly/monthly) | Sensor | Controller with the Omada Threat Management API — not on the free cloud tier (see below); can be disabled in Options |
| Client sensors, presence, block/unblock, reconnect | Sensor, Binary Sensor, Device Tracker, Switch, Button | Selected client (RSSI/SNR/power-save are wireless-only; block/unblock and reconnect need write access) |

> **World heatmap card:** Threat heatmap sensors feed the companion [`ha-world-heatmap-card`](https://github.com/bullitt186/ha-world-heatmap-card), a generic Lovelace card for any sensor exposing this attribute shape. This integration is backend-only — install the card separately to visualize the data.

> **Free cloud accounts won't work.** Omada Cloud/Central **Essentials** has no Open API support — confirmed by TP-Link support. Cloud mode needs the paid **Standard** tier or higher; otherwise use **Local** with a self-hosted controller. See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#authentication-errors) for the resulting error.

> **OC200 Open API support depends on firmware.** Open API is confirmed to work on firmware 6.2.10.18, but earlier versions may not expose it. Update the controller and check **Settings > Platform Integration > Open API**. If that option is unavailable, use another supported controller such as the OC300 or the free Software Controller.

> **Permissions:** Control entities (PoE, LED, SSID and radio-band switches,
> device actions, client actions, and firmware install) need the corresponding
> Open API write permissions. The site-wide LED switch is omitted when its
> permission probe is denied; other controls may still be created because Omada
> permissions can differ by endpoint. Viewer-only credentials retain monitoring.

---

## Installation

### HACS (Recommended)

1. Open **HACS → Integrations → ⋮ → Custom repositories**
2. Add `https://github.com/bullitt186/ha-omada-open-api` as **Integration**
3. Search for **TP-Link Omada Open API**, click **Download**, then restart Home Assistant
4. Go to **Settings → Devices & Services → Add Integration** and search for **TP-Link Omada Open API**

[![My Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=omada_open_api)

### Beta Versions

Beta versions (for example `1.11.0b1`) are published as GitHub pre-releases so
you can test upcoming fixes before the stable release. HACS offers them only if
you opt in:

1. Go to **Settings → Devices & Services → HACS**, open the device
   **TP-Link Omada Open API**, and enable and turn on its **Pre-release**
   switch entity
2. The integration's update entity now also offers beta versions; install it
   and restart Home Assistant

Alternatively, install a specific beta via **HACS → TP-Link Omada Open API → ⋮
→ Redownload**. To return to the stable channel, turn the switch off and use
**Redownload** to select the latest stable version. Please report beta problems
in the GitHub issue linked in the release notes.

### Manual

1. Download the [latest release](https://github.com/bullitt186/ha-omada-open-api/releases) and copy the `omada_open_api` folder into your `custom_components/` directory
2. Restart Home Assistant
3. Add the integration via **Settings → Devices & Services**

---

## Configuration

### Obtaining Credentials

#### For Cloud or Local controllers

1. Log in to the [TP-Link Omada Cloud Portal](https://omada.tplinkcloud.com) or your local controller's web UI
2. Go to **Settings → Platform Integration → OpenAPI**
3. Create an application to obtain your **Client ID**, **Client Secret**, and note your **Omada ID** (controller ID)

#### For Fusion Gateways

No API credentials needed — use the same **username** and **password** you use to log in to the gateway's web interface. The Omada Controller ID is auto-detected during setup.

### Setup Flow

The integration guides you through a multi-step configuration:

**Cloud / Local controllers:**

1. **Controller type** — Select `Cloud` or `Local`
2. **Region** (cloud) or **API URL** (local, e.g. `https://192.168.1.100:8043`)
3. **Credentials** — Omada ID, Client ID, Client Secret
4. **Sites** — Select one or more sites to monitor
5. **Clients** *(optional)* — Optionally filter by SSID, then select clients for presence detection
6. **Applications** *(optional)* — Select DPI-tracked applications for traffic sensors

**Fusion Gateways:**

1. **Controller type** — Select `Fusion Gateway`
2. **Gateway URL + Credentials** — Enter the gateway URL (e.g. `https://192.168.1.1`), username, and password
3. **Sites** — Auto-selected (Fusion gateways have a single site)
4. **Clients** *(optional)* — Optionally filter by SSID, then select clients for presence detection
5. **Applications** *(optional)* — Select DPI-tracked applications for traffic sensors

### Installation Parameters

The following parameters are required during the initial setup flow:

| Parameter | Step | Required | Description |
|---|---|---|---|
| **Controller Type** | 1 – Controller type | Yes | `Cloud` (TP-Link cloud-hosted), `Local` (self-hosted controller), or `Fusion Gateway` (built-in controller). Determines the authentication method and API endpoint used. |
| **Region** | 2 – Region *(cloud only)* | Yes (cloud) | Cloud region where your controller is deployed: **United States**, **Europe**, or **Asia Pacific (Singapore)**. Sets the API base URL automatically. |
| **Controller URL** | 2 – Local URL *(local/fusion)* | Yes (local/fusion) | Full URL of your controller, including protocol and port (e.g., `https://192.168.1.100:8043` for local, `https://192.168.1.1` for Fusion). |
| **Verify TLS certificate** | 2 – Local URL *(local only)* | Yes | Controls HTTPS certificate validation for local controllers. Defaults to enabled for new setups. Disable it to connect to a hardware controller (e.g. OC200/OC300) that serves its factory self-signed certificate. |
| **Username** | 2 – Fusion credentials *(fusion only)* | Yes (fusion) | Web interface login username for the Fusion Gateway. |
| **Password** | 2 – Fusion credentials *(fusion only)* | Yes (fusion) | Web interface login password for the Fusion Gateway. |
| **Omada ID** | 3 – Credentials *(local/cloud)* | Yes (local/cloud) | The MSP ID or Customer ID from your Open API application. Found in **Settings → Platform Integration → Open API** in the Omada controller. |
| **Client ID** | 3 – Credentials *(local/cloud)* | Yes (local/cloud) | OAuth2 Client ID from your Open API application. Generated when creating a new application in the controller. |
| **Client Secret** | 3 – Credentials *(local/cloud)* | Yes (local/cloud) | OAuth2 Client Secret from your Open API application. Shown once when the application is created — copy and store it securely. |
| **Sites** | 4 – Site selection | Yes | One or more Omada sites to monitor. Fusion gateways with a single site are auto-selected. All devices and clients under the selected sites become available as Home Assistant entities. |
| **Clients** | 5 – Client selection | No | Network clients to track for presence detection and per-client metrics. The optional SSID filter narrows the wireless-client list while always retaining wired clients. Can be modified later via Options. All known clients are listed, online clients first. Controllers without the v2 clients endpoint (Fusion gateways, software controller 5.15) list online clients only. The same applies when the controller needs more than 30 seconds to list all clients of a site, for example after thousands of past guests. |
| **Applications** | 6 – Application selection | No | DPI-tracked applications for per-client traffic monitoring (upload/download sensors). Requires DPI enabled on the gateway. Can be modified later via Options. |

**Network requirements:**
- Cloud: outbound HTTPS (443) to TP-Link cloud
- Local: network access to your controller's API port (typically 8043)
- Fusion: HTTPS access to the gateway's IP (port 443)

### TLS Certificate Verification

The **Verify TLS certificate** toggle appears on the local controller setup step
and in the reconfigure flow. It controls whether HTTPS connections to a local
controller validate the server's certificate.

- New setups default to **enabled** (verification on).
- Entries created before this setting existed keep verification **disabled**
  until you change it, so controllers with the factory self-signed certificate
  keep working after upgrading.
- Disable it for LAN-only hardware controllers (OC200/OC300) that serve the
  factory self-signed certificate.
- To keep verification enabled, install a certificate that Home Assistant
  trusts instead — see [TROUBLESHOOTING.md](TROUBLESHOOTING.md#tls-certificate-verification-failed--self-signed-certificates).

Change the setting later via **Settings → Devices & Services → TP-Link Omada Open API → ⋮ → Reconfigure**.

---

## Entities

### Per Device (AP, Switch, Gateway)

Entity IDs depend on the names assigned by Home Assistant. The examples below
show the entity families rather than an exhaustive list for every hardware
combination.

| Platform | Examples | Description |
|---|---|---|
| Sensor | `sensor.office_ap_connected_clients`, `sensor.office_ap_guest_clients` | Total, wired, wireless, and guest client counts where the device reports them |
| Sensor | `sensor.office_ap_uptime`, `sensor.office_ap_cpu_utilization`, `sensor.office_ap_memory_utilization` | Device diagnostics, including type, tag, detail status, IP/IPv6, uplink, link speed, and temperature when available |
| Sensor | `sensor.office_ap_daily_download`, `sensor.office_ap_daily_upload` | Daily device traffic totals; APs also expose live RX/TX activity (when the controller refreshes its counters less often than the integration polls, the last rate is held for three polls, and at least 5 minutes, instead of dropping to 0) |
| Sensor | `sensor.office_ap_clients_2_4_ghz`, `sensor.office_ap_tx_utilization_2_4_ghz` | Per-band client counts and TX/RX/interference/busy utilization for supported 2.4, 5, 5-2, and 6 GHz radios; utilization entities are disabled by default |
| Sensor | `sensor.office_ap_channel_5_ghz`, `sensor.office_ap_channel_width_5_ghz`, `sensor.office_ap_tx_power_5_ghz` | Actual channel, channel width (as the controller reports it, e.g. `80MHz`) and TX power in dBm per supported radio; disabled by default |
| Sensor | `sensor.main_switch_poe_power_used`, `sensor.main_switch_port_3_poe_power` | PoE budget, used, remaining, and per-port power |
| Binary Sensor | `binary_sensor.office_ap_status` | Online/offline connectivity |
| Device Tracker | `device_tracker.office_ap` | Infrastructure-device presence |
| Switch | `switch.main_switch_port_3_poe` | Per-port PoE control |
| Switch | `switch.office_ap_led`, `switch.office_ap_5_ghz_radio` | Per-AP LED and radio-band controls |
| Switch | `switch.guest_wifi_broadcast`, `switch.office_ap_guest_wifi` | Site-wide SSID broadcast and per-AP SSID override controls |
| Button | `button.office_ap_reboot`, `button.office_ap_locate` | Reboot and locate actions |
| Update | `update.office_ap_firmware` | Installed/latest firmware, release notes, progress, and install action |

### Per Site

| Platform | Example | Description |
|---|---|---|
| Sensor | `sensor.home_total_clients` | Total, wired, wireless, and guest clients across the site |
| Sensor | `sensor.home_poe_consumption` | Aggregate PoE consumption |
| Switch | `switch.home_led` | Site-wide device LED control |
| Button | `button.home_wlan_optimization` | Start WLAN/RF optimization |
| Binary Sensor | `binary_sensor.home_wlan_optimization_running` | WLAN optimization running state |
| Sensor | `sensor.home_guest_wifi_wi_fi_password` | Opt-in, one per SSID (see Site Entity Settings): time the SSID name or pre-shared key last changed; attributes `ssid`, `password`, `wifi_qr`, `security`, `guest`, `hidden`, `wlan_name` |

### Per Gateway WAN Port

| Platform | Example | Description |
|---|---|---|
| Sensor | `sensor.gateway_wan_1_download_rate` | Download/upload rate and total traffic per WAN port |
| Sensor | `sensor.gateway_wan_1_latency` | Latency, packet loss, IP address, link speed, and optional IPv6 address |
| Binary Sensor | `binary_sensor.gateway_wan_1_connected` | Physical WAN connection; a separate internet sensor shows reachability and turns off when the gateway's online detection reports the port offline |
| Button | `button.gateway_wan_1_run_speed_test` | Start a Fusion WAN speed test |
| Binary Sensor | `binary_sensor.gateway_wan_1_speed_test_running` | Speed-test running state |
| Sensor | `sensor.gateway_wan_1_speed_test_download` | Last speed-test download, upload, latency, and completion time; diagnostic and disabled by default |

WAN speed-test entities are available only where Fusion exposes a supported
WAN port and can be disabled under **Options → Gateway Entity Settings**.

### Per VPN Tunnel and Peer

| Platform | Example | Description |
|---|---|---|
| Binary Sensor | `binary_sensor.gateway_work_vpn` | Connection state for each site-to-site, VPN server, or VPN client tunnel |
| Sensor | `sensor.gateway_work_vpn_connected_peers` | Connected peer count; additional disconnected/total peer and listen-port diagnostics are disabled by default |
| Binary Sensor | `binary_sensor.gateway_work_vpn_phone` | Per-peer connection state for server and site-to-site tunnels |
| Sensor | `sensor.gateway_work_vpn_phone_bytes_received` | Per-peer bytes, packets, remote IP, and connected-since diagnostics; disabled by default |
| Sensor | `sensor.gateway_outbound_vpn_bytes_received` | VPN-client bytes, packets, remote IP, and connected-since diagnostics; disabled by default |

VPN monitoring can be disabled under **Options → Gateway Entity Settings**.
Unsupported fields remain unavailable instead of being guessed from another VPN
type's schema.

### Per Client

| Entity | Example | Description |
|---|---|---|
| Sensor | `sensor.johns_iphone_ip_address` | Current IP |
| Sensor | `sensor.johns_iphone_connection_status` | Controller-reported connection status |
| Sensor | `sensor.johns_iphone_signal_strength` | Signal quality (%) |
| Sensor | `sensor.johns_iphone_rssi` | Signal strength (dBm) |
| Sensor | `sensor.johns_iphone_snr` | Signal-to-noise ratio (dB) |
| Sensor | `sensor.johns_iphone_ssid` | Connected network |
| Sensor | `sensor.johns_iphone_connected_to` | Connected AP / switch |
| Sensor | `sensor.johns_iphone_downloaded` | Total downloaded (MB) |
| Sensor | `sensor.johns_iphone_uploaded` | Total uploaded (MB) |
| Sensor | `sensor.johns_iphone_rx_activity` | RX rate (MB/s) |
| Sensor | `sensor.johns_iphone_tx_activity` | TX rate (MB/s) |
| Sensor | `sensor.johns_iphone_uptime` | Client uptime |
| Binary Sensor | `binary_sensor.johns_iphone_power_save` | Power-save mode (wireless) |
| Device Tracker | `device_tracker.johns_iphone` | Presence detection; attributes `ssid`, `connected_ap`, `connected_switch`, `connection_type`, and for wireless clients `band` (2.4 GHz / 5 GHz / 6 GHz) and `channel` |
| Switch | `switch.johns_iphone_network_access` | Block / unblock client |
| Button | `button.johns_iphone_reconnect` | Reconnect wireless client |

### Per Client + Application (DPI)

| Entity | Example | Description |
|---|---|---|
| Sensor | `sensor.johns_iphone_youtube_download` | App download traffic (auto-scaled) |
| Sensor | `sensor.johns_iphone_youtube_upload` | App upload traffic (auto-scaled) |

Application traffic sensors auto-scale their unit (B, KB, MB, GB, TB) and
reset daily at midnight.

### Per Site — Threat Heatmap

| Entity | Example | Description |
|---|---|---|
| Sensor | `sensor.office_site_threat_heatmap_hourly` | Threat count, rolling last 60 minutes |
| Sensor | `sensor.office_site_threat_heatmap_daily` | Threat count, rolling last 24 hours |
| Sensor | `sensor.office_site_threat_heatmap_weekly` | Threat count, rolling last 7 days |
| Sensor | `sensor.office_site_threat_heatmap_monthly` | Threat count, rolling last 30 days |

One set of four per selected site. State is the raw threat count for a rolling window (relative to "now", never calendar-aligned). Attributes carry `source`, `site_id`, `site_name`, `window`, `window_start`/`window_end`, `total_rows`, `fetched_rows`, `skipped_rows`, `max`, and a `points` array (`lat`, `lon`, `country`, `value`, sample IPs, top signatures/activities, severities) — the shape [`ha-world-heatmap-card`](https://github.com/bullitt186/ha-world-heatmap-card) consumes. Disable under **Options → Site Entity Settings**; unsupported controllers just leave the sensors `unavailable`.

---

## Actions

### `omada_open_api.debug_ssid_switches`

Writes SSID switch diagnostics (write access, SSIDs per site, created SSID switch entities) to the Home Assistant log. Use it when SSID switches are missing.

| Field | Required | Description |
|---|---|---|
| `config_entry_id` | No | Omada config entry to inspect. If omitted, the first loaded Omada integration is used. |

The action fails with a clear error if the entry does not exist or is not loaded. See [TROUBLESHOOTING.md](TROUBLESHOOTING.md#debug-services) for how to read the output.

### `omada_open_api.track_clients` and `omada_open_api.untrack_clients`

Change which clients are tracked without opening the options flow, for example from an automation or a dashboard button. They change the same *Selected clients* option as the options flow, so the entry reloads afterwards and creates or removes the clients' entities, like after saving the options.

| Field | Action | Required | Description |
|---|---|---|---|
| `macs` | both | `untrack_clients`: yes; `track_clients`: unless `all_connected` is set | MAC addresses, in any separator style. |
| `all_connected` | `track_clients` | No | Also track every client the controller lists as connected now. |
| `config_entry_id` | both | No | Omada config entry to change. If omitted, the first loaded Omada integration is used. |

Clients that are already tracked (or not tracked) are skipped; if nothing changes, the entry is not reloaded.

### `omada_open_api.rename_client`

Sets the name of a client on the controller. Only the controller's name changes: a name you gave the device in Home Assistant is not touched and keeps precedence. The integration shows the new controller name after the next poll.

| Field | Required | Description |
|---|---|---|
| `mac` | Yes | MAC address of the client, in any separator style. |
| `name` | Yes | New name of the client. |
| `config_entry_id` | No | Omada config entry to use. If omitted, the first loaded Omada integration is used. |

The client's site is taken from the clients the controller lists as connected. For a client that is not connected, the action works only if the entry has a single site.

## Automation Examples

### Alert When an AP Goes Offline

```yaml
automation:
  - alias: "AP offline alert"
    trigger:
      - platform: state
        entity_id: binary_sensor.living_room_ap_status
        to: "off"
    action:
      - action: notify.mobile_app
        data:
          title: "Network Alert"
          message: "Living Room AP is offline!"
```

### Presence-Based Welcome Home

```yaml
automation:
  - alias: "Welcome home"
    trigger:
      - platform: state
        entity_id: device_tracker.johns_iphone
        to: "home"
    action:
      - action: light.turn_on
        target:
          entity_id: light.entrance
```

### High CPU Alert

```yaml
automation:
  - alias: "High CPU on switch"
    trigger:
      - platform: numeric_state
        entity_id: sensor.main_switch_cpu_utilization
        above: 80
        for: "00:05:00"
    action:
      - action: persistent_notification.create
        data:
          title: "Performance Alert"
          message: "Main switch CPU above 80% for 5 minutes"
```

### Notify When a Wi-Fi Password Changes

Needs **SSID password sensors** (Options → Site Entity Settings).

```yaml
automation:
  - alias: "Guest Wi-Fi password changed"
    trigger:
      - platform: state
        entity_id: sensor.home_guest_wifi_wi_fi_password
        not_from: [unavailable, unknown]
    action:
      - action: notify.mobile_app_phone
        data:
          title: "Guest Wi-Fi password changed"
          message: >-
            {{ state_attr(trigger.entity_id, 'ssid') }} got a new password at
            {{ as_local(as_datetime(trigger.to_state.state)).strftime('%H:%M') }}.
```

The message leaves the password out on purpose: a push notification passes
through an outside service.

### Disable PoE at Night

```yaml
automation:
  - alias: "Disable PoE on port 5 at night"
    trigger:
      - platform: time
        at: "23:00:00"
    action:
      - action: switch.turn_off
        target:
          entity_id: switch.main_switch_port_5_poe
```

---

## Use Cases

- **Network dashboard** — device status, client counts, CPU/memory, PoE budgets at a glance
- **Presence detection** — trigger lights/locks/thermostat from device trackers
- **PoE scheduling** — power cameras/APs/phones down at night, back up in the morning
- **Firmware management** — get notified and install updates from HA
- **Bandwidth alerts** — flag a client or app exceeding a traffic threshold
- **Guest network automation** — toggle SSID broadcast by time, presence, or switch
- **Infrastructure health** — alert on sustained high CPU/memory for proactive maintenance

---

## Presence-only automatic client discovery (#88)

**Off by default for existing and new installations** to avoid creating
hundreds of unexpected entities. Under **Configure → Device Tracker Settings**,
enable *Automatically discover client presence trackers* explicitly. This
creates presence-only `device_tracker` entities for
active clients, without having to pick them one by one. It uses the site's
**already-fetched active client list** and makes **no additional per-client
API calls**. Selected clients keep their richer sensors and controls.

Automatic discovery creates exactly one lightweight tracker per client that
passes the configured filters. For example, 250 matching MAC addresses can
create 250 tracker entities, but no bandwidth sensors, switches, buttons, or
extra API requests. Review the filters before enabling it on a large network.

- **Roaming does not create another device.** A normalized MAC is the
  device's identity, while SSID, access point, band and signal metrics are
  changing properties of that same device. Crossing SSIDs or sites updates
  the same tracker and keeps Home Assistant customizations.
- **Wi-Fi signal reporting defaults to enabled.** The existing tracker gains
  three optional attributes where actually reported by the controller:
  `rssi_dbm` (dBm), `snr_db` (dB), and `signal_strength_percent` (%).
  These are **not additional entities**, do not trigger per-client polling,
  and remain absent for missing measurements or wired clients. Turn them off
  under Device Tracker Settings without disabling presence discovery.
- One entity per normalized client MAC is created across sites, using the
  same unique ID as a manually selected client. Enabling this feature never
  creates a second tracker for an already-selected client.
- You can select exact SSID names to limit wireless discovery; an empty
  selection permits every SSID. Wired clients are controlled separately and
  are included by default. Guest clients and locally administered
  (private/randomized) MAC addresses are excluded by default: a private MAC
  can change over time, so the same physical device would otherwise create
  multiple trackers. Additional options can exclude unnamed clients and
  specific MAC addresses.
- Changing the client name or moving between sites preserves the entity ID.
  Existing custom names and automation references stay in the registry.
- Each tracker exposes `mac`, plus `ip` and `host_name` while online. An
  offline tracker keeps its last known name, SSID, band, and connection type,
  also across Home Assistant restarts; live values such as channel and
  signal are shown only while the client is online.
- Missing clients become **away** (after the configured disconnect grace
  period). After 30 days by default, the integration removes an absent
  auto-created tracker from the entity registry. The retention period is
  configurable from 0 to 3650 days; `0` disables deletion. Cleanup runs only
  after complete successful client polls, never after an API failure. If its
  device has any other registry entity, the device itself is retained.
- Automatic registry deletion also removes custom names, area assignments,
  disabled-state choices, and other registry customizations attached only to
  that tracker. A returning client is discovered as a new registry entry.
- Discovering 200+ devices can enlarge Home Assistant's registry. Discovery
  starts **disabled** and requires an explicit opt-in, including after an
  upgrade. Disabling it later stops new discovery; existing auto-trackers
  continue to age according to the retention period (`0` keeps them forever).
- This is independent of the selected-client bandwidth/signal switches and
  of application-traffic selection. It does not enable expensive per-client
  traffic polling or change application traffic settings.
- Radio bands are derived only from the reported `radioId`, never from a
  channel-number heuristic (6 GHz channels can overlap 2.4 GHz numbering).

## Options

After initial setup, go to **Settings → Devices & Services → TP-Link Omada Open API → Configure** to access a menu with the following configuration options:

> **Verify TLS certificate** is stored alongside the other entry data rather
> than in this menu. Change it through **Reconfigure** — see
> [TLS Certificate Verification](#tls-certificate-verification).

### Client Selection

Add or remove tracked network clients. Selected clients receive device trackers
and per-client monitoring entities.

| Parameter | Type | Description |
|---|---|---|
| **Filter by SSID** | Multi-select | Restricts the displayed wireless clients to selected SSIDs; wired clients always remain visible and clients hidden by the filter keep their existing selection. |
| **Clients to Track** | Multi-select | Select clients to create entities for. All known clients are listed, online clients first. Only online clients are listed on controllers without the v2 clients endpoint, and when the controller needs more than 30 seconds to list all clients of a site, for example after thousands of past guests. Selected clients the controller no longer lists stay selected and are shown by MAC address. |

### Device Tracker Settings

| Parameter | Default | Description |
|---|---:|---|
| **Client disconnect timeout** | 0 min | Accepts 0–60 minutes. Keeps a tracked client `home` for a grace period after it disappears, avoiding false away events during brief Wi-Fi disconnects. `0` marks it away immediately. |
| **Automatically discover client presence trackers** | Off | Creates one presence-only tracker for each matching active client. |
| **Remove absent auto-discovered trackers after** | 30 days | Accepts 0–3650 days; `0` keeps registry entries indefinitely. |
| **Wireless networks** | All | Limits wireless discovery to selected SSIDs. |
| **Include wired clients** | On | Allows clients without a wireless connection. |
| **Exclude guest clients** | On | Prevents temporary guest-network clients from creating trackers. |
| **Exclude private/randomized MAC addresses** | On | Skips locally administered MAC addresses, which may rotate. |
| **Require a client name** | Off | Skips clients for which the controller reports neither a name nor hostname. |
| **Excluded clients** | None | Explicit MAC-address denylist for automatic discovery. |
| **Include Wi-Fi signal attributes** | On | Adds reported RSSI, SNR, and signal-strength values as attributes, not extra entities. |

### Application Selection

Add or remove tracked DPI applications for per-client traffic monitoring. Each selected application creates upload and download sensors for every tracked client. While at least one application is selected, every application traffic polling cycle makes one API request per tracked client; with many tracked clients, keep the application list short or raise the application traffic polling interval. Clearing the selection stops application traffic polling.

| Parameter | Type | Description |
|---|---|---|
| **Applications to Track** | Multi-select | List of DPI-tracked applications discovered on your network. Requires DPI (Deep Packet Inspection) to be enabled on your gateway. Traffic data resets daily at midnight. |

### Update Intervals

Configure how frequently each data type is polled from the Omada controller. Lower values give more responsive updates but increase API load.

| Parameter | Default | Range | Description |
|---|---|---|---|
| **Device polling interval** | 60 s | 30 – 3600 s | How often infrastructure device data (APs, switches, gateways) is refreshed. Affects status, CPU, memory, uptime, PoE, and firmware sensors. |
| **Client polling interval** | 30 s | 30 – 3600 s | How often client data is refreshed. Affects device trackers, RSSI, SNR, traffic, and activity rate sensors. |
| **Application traffic polling interval** | 300 s | 30 – 3600 s | How often per-client application traffic data is refreshed. Higher values recommended since DPI data updates less frequently on the controller. |
| **Gateway ACL polling interval** | 60 s | 30 – 3600 s | How often gateway ACL rules are fetched. Only used when the gateway ACL rule switches are enabled; raise it if you rarely change ACLs in the controller. |

### Device Entity Settings

All categories default to enabled. Disabling a category prevents its entities
from being created.

| Parameter | Description |
|---|---|
| **Daily bandwidth sensors** | Device download/upload totals |
| **Client count sensors** | Per-device total, wired, wireless, guest, and per-band counts where supported |
| **Diagnostic sensors** | CPU, memory, uptime, IP, firmware, topology, temperature, and similar diagnostics |
| **Radio utilization sensors** | AP TX, RX, interference, channel-busy, channel, channel-width and TX-power sensors per supported band |

Disabling **Radio utilization sensors** also skips the per-AP radio query
that only these sensors use (one request per access point every 5 minutes); the
AP activity rate sensors keep reading their traffic counters. Entities created
before a category was disabled stay in the entity registry as unavailable, so
customizations are kept; remove them there if you no longer need them.

### Client Entity Settings

All categories default to enabled. Disabling a category prevents its entities
from being created.

| Parameter | Description |
|---|---|
| **Bandwidth sensors** | Downloaded/uploaded totals and RX/TX activity rates |
| **Signal sensors** | Signal strength, RSSI, and SNR |
| **Network access switch** | Client block/unblock control |
| **Reconnect button** | Wireless-client reconnect action |

### Site Entity Settings

| Parameter | Default | Description |
|---|---|---|
| **Threat heatmap sensors** | Enabled | Enables/disables the four threat heatmap sensors (hourly/daily/weekly/monthly) per site. Disable if your controller doesn't support the Omada Threat Management endpoint. |
| **SSID password sensors** | Disabled | Creates one diagnostic sensor per SSID on the site device. Its state is the time the SSID name or pre-shared key last changed (kept across restarts), so an automation can notify on a change. Attributes: `ssid`, `password`, `wifi_qr` (a `WIFI:T:WPA;S:…;P:…;;` payload for a QR-code card), `security`, `guest`, `hidden`, `wlan_name`. The key is read from the SSID detail endpoint every 5 minutes, one request per SSID. The key and the QR payload are held in memory only: they are not written to the recorder, to the restore state (`.storage/core.restore_state`) or into backups; to tell a restart from a change, only the change time and a salted hash of name and key are stored. They are in the state machine, though, so every Home Assistant user who can see the entity can read the key. Open networks have no `password`. |

### Gateway Entity Settings

| Parameter | Default | Description |
|---|---|---|
| **VPN monitoring sensors** | Enabled | Creates one primary connection binary sensor for every site-to-site, VPN server, and VPN client tunnel. Tunnel peer/client telemetry is available as diagnostic entities. A VPN client exposes its own traffic, remote IP, and connection-time diagnostics rather than misleading peer counts. |
| **WAN speed test** | Enabled | Creates a **Run speed test** button, a **Speed test running** binary sensor, and diagnostic download, upload, latency, and last-test-result sensors for each WAN port supported by the gateway. Run the button from the device page or dashboard; the running entity is on while Omada reports the test in progress. |
| **Gateway ACL rule switches** | Disabled | Creates one configuration switch per gateway ACL rule to enable or disable it. Both gateway ACL config modes are supported (through profiles: `osg-acls`; custom: `osg-custom-acls`), detected from the controller. The state is read from the controller, so it follows changes made in the Omada UI (polled every 60 s by default, see Update Intervals). Toggling reads the current rule first; profile mode writes it back with only its status changed, custom mode uses the batch-edit endpoint. Rules the controller cannot return through the Open API (it answers `General error` for them) are skipped. This happens for rules whose stored data lacks fields such as `stateMode`; opening such a rule in the Omada UI and saving it once without changes makes it readable, and its switch then appears. Requires write access; read-only credentials get no switches and the ACL list is not polled. |

Saving an option reloads the integration. Disabled VPN, WAN speed-test and
ACL-switch features neither create entities nor poll their optional API endpoints.

---

## Supported Devices

All TP-Link Omada SDN devices accessible via the Open API are supported:

- **Controllers**: OC300, software controllers, cloud-managed controllers, and OC200 controllers running firmware that exposes Open API (confirmed on 6.2.10.18)
- **Fusion Gateways**: TP-Link Omada Fusion series (built-in controller, no separate hardware controller required)
- **Access Points**: EAP series (WiFi 5/6/6E/7, indoor & outdoor)
- **Switches**: JetStream and Smart Managed switches (PoE and non-PoE)
- **Gateways**: ER and SafeStream series
- **Clients**: Any device connected to the Omada network (wireless and wired)

> **Fusion + Traditional side by side**: You can add both a Fusion Gateway and a traditional Omada controller in the same Home Assistant instance — each as its own integration entry with independent authentication and polling.

Device availability depends on your controller's firmware version and API access level. See [Features](#features) for the OC200 and free-cloud-tier limitations.

---

## Known Limitations

- **Cloud dependency**: Cloud controllers require internet connectivity
- **DPI required**: Application traffic monitoring needs DPI enabled on the gateway
- **Local controller**: Requires Open API enabled (not available on all firmware versions)
- **Fusion Gateway**: Single-site only; no Open API app creation UI (uses web-session auth instead)
- **API rate limits**: Respected automatically; rarely an issue with default polling intervals
- **Viewer-only credentials**: Monitoring remains available, but controls require the matching endpoint permissions; only the site-wide LED switch has a setup-time permission probe

---

## Removing the Integration

**Settings → Devices & Services → TP-Link Omada Open API → ⋮ → Delete**, then confirm. This removes all entities and devices it created. To also clear config data/tokens, delete the `custom_components/omada_open_api` folder afterward.

---

## Getting Help & Contributing

Something not working? See [TROUBLESHOOTING.md](TROUBLESHOOTING.md). Want to contribute code, report a bug, or request a feature? See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## License

This project is licensed under the **MIT License** — see [LICENSE](LICENSE) for details.

**Acknowledgments**: Home Assistant community, TP-Link for the Omada Open API, HACS for custom component distribution.

---

[![GitHub stars](https://img.shields.io/github/stars/bullitt186/ha-omada-open-api.svg?style=social)](https://github.com/bullitt186/ha-omada-open-api/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/bullitt186/ha-omada-open-api.svg?style=social)](https://github.com/bullitt186/ha-omada-open-api/network)
