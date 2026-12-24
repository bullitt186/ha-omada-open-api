# Troubleshooting

## Integration Not Loading

1. Check Home Assistant logs at **Settings → System → Logs**
2. Verify `custom_components/omada_open_api/manifest.json` exists
3. Restart Home Assistant after installation

## Authentication Errors

1. Double-check Client ID, Client Secret, and Omada ID — no extra spaces
2. Verify region (cloud) or API URL (local) is correct
3. Ensure outbound HTTPS is not blocked by a firewall
4. Use **Settings → Devices & Services → TP-Link Omada Open API → Reauthenticate** to re-enter credentials

The setup form reports **Failed to connect** when the controller answers with an HTTP error (for example 500 or 503) and **Invalid authentication** when it rejects the credentials or answers with an Omada error code. On a Fusion gateway, a site list the gateway refuses is reported the same way instead of as "no sites found".

> **"Controller ID not exist" (error -7131)?** Re-copying the Omada ID won't help — the free Omada Cloud/Central Essentials tier has no Open API at all (see [README → Features](README.md#features)). Upgrade to Standard, or switch to **Local** with a self-hosted controller.

## TLS Certificate Verification Failed / Self-Signed Certificates

v1.10.0 began enforcing TLS certificate verification for local OpenAPI
controllers. Controllers that serve the factory self-signed certificate — most
commonly LAN-only OC200/OC300 hardware controllers — then failed with
`certificate verify failed`, and the config entry could not be set up. This
release softens that behavior so affected entries reconnect without user action:

- Entries created before the setting existed keep verification **disabled**,
  restoring connectivity to self-signed controllers on upgrade.
- New setups default to verification **enabled** and show a **Verify TLS
  certificate** toggle on the local controller setup step.
- When setup hits a certificate failure it now logs a warning naming the toggle
  and retries instead of failing permanently.

To change the setting, use **Settings → Devices & Services → TP-Link Omada Open
API → ⋮ → Reconfigure** and toggle **Verify TLS certificate**. The reconfigure
form re-validates the connection, so re-enter your credentials when prompted.

Disable verification if your controller serves its factory self-signed
certificate. Verification protects against machine-in-the-middle attacks on the
LAN, so prefer one of these free alternatives when possible:

1. **Let's Encrypt via a DNS-01 challenge** for a DNS name that resolves on the
   LAN. DNS-01 proves control of the domain without exposing the controller to
   the internet, and the issued certificate is trusted by Home Assistant.
2. **An internal certificate authority** whose root certificate is imported into
   Home Assistant's trusted CA store. Issue a certificate for the controller's
   DNS name or IP from that CA and keep verification enabled.

## No Entities Created

1. Verify you selected at least one site during setup
2. Check that devices and clients exist in your Omada Controller
3. Check logs for coordinator update errors

## Missing Application Traffic Sensors

1. Enable **DPI** on your gateway: Omada Controller → Gateway → Settings → DPI
2. Verify applications were selected during setup (or add them via Options → Application selection)
3. Application data resets daily at midnight

## Missing VPN or WAN Speed-Test Entities

1. In **Settings → Devices & Services → TP-Link Omada Open API → Configure → Gateway Entity Settings**, confirm the relevant feature is enabled.
2. VPN entities are created only for configured tunnels. The primary tunnel entity is a connectivity binary sensor named after the tunnel; peer/client telemetry is diagnostic and disabled by default.
3. WAN speed-test entities require a gateway WAN port that exposes the speed-test endpoint. Use the **Run speed test** button and watch the **Speed test running** binary sensor while Omada performs the test.
4. After adding or removing a VPN tunnel in Omada, wait for the next device polling interval or reload the integration.
5. Some controllers require a VPN type filter on the VPN stats endpoints. The integration then queries each VPN type separately (site-to-site IPsec and WireGuard; server and client L2TP, PPTP, IPsec, OpenVPN, and WireGuard, as the controller accepts them). If the log shows `VPN stats are not supported by this controller; retrying hourly`, the controller rejected every request for that VPN type. The warning appears once, and the integration checks again every hour.

## Entities Showing "Unavailable"

1. Confirm the device is online in the Omada Controller
2. Check logs for API errors
3. Try increasing the polling interval via Options if you hit rate limits
4. With many tracked clients, the largest API load is per-client application traffic: every polling cycle makes one request **per tracked client** while at least one application is selected. Reduce it by deselecting applications (Options → Application selection) or raising the application traffic polling interval. The client bandwidth sensors toggle only controls the RX/TX and traffic sensors; it does not affect application traffic polling.

Transient API failures raise `UpdateFailed`, which triggers Home Assistant's automatic back-off and retry — a brief "Unavailable" during a controller hiccup is expected and should self-resolve.

## Slow Setup or Polling on a Site With Many Known Clients

The controller keeps every client it has seen, and listing all of them is slow: on one controller with 14,042 known clients a single page of 1,000 took 17 seconds ([#263](https://github.com/bullitt186/ha-omada-open-api/issues/263)). The integration reads that full list at setup and in the client picker of the options flow, so these can be slow or time out on such a site. Regular polling reads only online and blocked clients. As a workaround, lower the retention in the controller under **History Data Retention → Connected Client**, for example to one month; a guest network with many short visits then keeps far fewer known clients.

## PoE Switching Fails With `-1001`

Some controller and switch combinations reject the Open API's dedicated PoE
endpoints. Both `multi-ports/poe-mode` and `multi-ports/profile-override`
answer `-1001 Invalid request parameters`, while other write calls with the
same credentials succeed. This has been seen on Software Controller 6.2.14.11
with a JetStream SG2428LP and on Agile Series (ES) switches.

The integration detects this and sets PoE by patching the port object
instead, so the PoE switch entities work without any configuration change.
The fallback sends only the PoE mode plus the port's own profile and
operation mode, both read back from the controller, so it cannot overwrite a
port's VLAN, speed or profile settings.

If PoE switching still fails, the error code tells you where to look:

- `-1005` or `-1007` — the API application lacks *Site Device Manager Modify*
- `-39737` — the controller reports profile override as disabled and the
  fallback could not enable it; enable **Profile Overrides** for that port in
  the Omada UI

## Token Errors

Token refresh is fully automatic: OAuth2 tokens refresh 5 minutes before expiry, and an expired or rejected refresh token (including `-1001 Invalid request parameters`) triggers full re-authentication via client credentials. Controllers differ in the body they accept for the refresh: the integration sends it form-encoded and, if the controller answers that this Content-Type is not supported, sends it once more as JSON and keeps using JSON until Home Assistant restarts or the integration is reloaded. If you see persistent token errors in logs, authentication itself has failed (raising `ConfigEntryAuthFailed`) — use the **Reauthenticate** flow to obtain fresh credentials.

Version 1.10.1 sent the refresh request in a format that controllers reject with `-1001`, which required a manual reauthentication roughly every two hours. Update to 1.11.0 or later.

## Reconfiguring the Integration

To change the controller type, API URL, credentials, or selected sites without deleting and re-adding the integration, use **Settings → Devices & Services → TP-Link Omada Open API → ⋮ → Reconfigure**. The reconfigure flow walks through the same steps as initial setup and preserves your options (clients, applications, intervals).

## Repair Notifications

The integration may create repair notifications under **Settings → Repairs**:

- **Read-only API credentials** — Your API application has viewer-only permissions. Device controls (PoE, LED, reboot) are unavailable. Update the application permissions in your Omada controller.
- **No gateway for DPI tracking** — You selected applications for traffic tracking but no gateway was found. DPI requires an Omada gateway in your network.

## Diagnostics

**Settings → Devices & Services → TP-Link Omada Open API → ⋮ → Download diagnostics** produces a JSON file with config data, coordinator summaries (device/client counts, tracked apps), write-access status, and site device info. Tokens, secrets, MAC addresses, and IPs are redacted automatically.

## Debug Services

### `omada_open_api.debug_ssid_switches`

Dumps SSID switch entity diagnostics for a config entry to the HA log — useful when entities aren't created as expected.

```yaml
action: omada_open_api.debug_ssid_switches
data:
  config_entry_id: "your_config_entry_id_here"
```

`config_entry_id` is optional; without it, the first loaded Omada integration is used.
