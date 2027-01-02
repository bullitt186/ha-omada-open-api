# Changelog

All notable changes are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions: [SemVer](https://semver.org/).

## [Unreleased]

### Added

- Client trackers of wireless clients expose the negotiated link rates
  `tx_rate` and `rx_rate` in Mbit/s (the controller's `txRate`/`rxRate`), so
  cards can show the TX/RX link speed of clients behind an access point. An
  unreported or zero rate is left out
  ([#272](https://github.com/bullitt186/ha-omada-open-api/issues/272)).
- Per-band sensors for the actual channel, channel width and TX power (dBm) of
  each access point radio, disabled by default and controlled by the *Radio
  utilization sensors* option; no additional controller requests
  ([#255](https://github.com/bullitt186/ha-omada-open-api/issues/255)).
- New action `omada_open_api.rename_client` sets a client's name on the
  controller. A name given to the device in Home Assistant keeps precedence
  ([#246](https://github.com/bullitt186/ha-omada-open-api/issues/246)).
- New actions `omada_open_api.track_clients` and `omada_open_api.untrack_clients`
  change the tracked clients without the options flow, for example from an
  automation, including tracking all currently connected clients. The entry
  reloads afterwards, as after saving the options
  ([#245](https://github.com/bullitt186/ha-omada-open-api/issues/245)).
- Optional per-rule switches can enable and disable gateway ACL rules in both
  profile and custom modes, with a configurable polling interval
  ([#145](https://github.com/bullitt186/ha-omada-open-api/issues/145); thanks
  @Ayuus in [#188](https://github.com/bullitt186/ha-omada-open-api/pull/188) and
  @Bjoern3003 in [#226](https://github.com/bullitt186/ha-omada-open-api/pull/226)).
- For contributors: a mock controller and a command that starts a throwaway Home
  Assistant against it, to try a change without an Omada controller (see
  [CONTRIBUTING.md](CONTRIBUTING.md#trying-a-change-without-a-controller)). The
  integration itself does not change.

### Fixed

- The integration loads again on controllers that answer the full client list
  with "API error -1: General error" (seen on an OC300 with controller
  6.4.0.57): it reads the online and the blocked clients instead. A tracked
  client that is offline stays unavailable until it connects, and the client
  selection does not offer offline clients there
  ([#305](https://github.com/bullitt186/ha-omada-open-api/issues/305), thanks to
  @WeirdSience).
- A Fusion gateway that ends the web session, for example after a restart of the
  gateway, no longer leaves the integration failing until it is reloaded: the
  integration logs in again and repeats the request
  ([#300](https://github.com/bullitt186/ha-omada-open-api/pull/300)).
- Controllers that accept only JSON for the token refresh (seen on 6.4.0.53 RC)
  no longer refuse every refresh and force a new login: when the controller says
  that the form-encoded request is not supported, the integration sends it as
  JSON. Other controllers are served as before
  ([#292](https://github.com/bullitt186/ha-omada-open-api/issues/292), thanks to
  @nareso for the report).
- The *WLAN optimization running* sensor was always unavailable, because the
  integration asked for the status at an address controllers do not know. It now
  shows whether an optimization is running
  ([#280](https://github.com/bullitt186/ha-omada-open-api/issues/280), thanks to
  @nareso for finding the right address).
- Development: committing from a git worktree no longer turns the repository into
  a bare one; a test created its folder with git's hook variables set.
- Development: agents run the tests of what they change while they work and
  everything once at the end; the stop hook can leave out its fast check
  (`AGENT_STOP_FAST_CHECK=off`).
- Development: mutation testing (`make mutate` and the weekly run) tests mutants
  again; it stopped before the first one because `hacs.json` was not copied into
  its working folder.
- The *WLAN optimization* button now belongs to the Site device, next to the
  *WLAN optimization running* sensor, instead of no device. The button keeps its
  entity ID and history. Its name is now *WLAN optimization* without the site
  name, which the device already carries; a name you set yourself stays
  ([#280](https://github.com/bullitt186/ha-omada-open-api/issues/280)).
- Development: the tests run again after the release of habluetooth 10; its
  version now follows Home Assistant's own constraint.
- HACS now names the real minimum Home Assistant version, 2026.10.0. The
  integration has needed it since 1.12.1, while HACS still offered it for
  2026.1.0 and later; on an older release setup failed with an import error.
  The minimum now follows the Home Assistant release the tests run against
  (ADR-0006).
- Setup and the client selection in the options no longer hang on sites with a
  very long client history (thousands of past guests): when the controller needs
  more than 30 seconds to list all clients, only the online clients are offered
  ([#256](https://github.com/bullitt186/ha-omada-open-api/issues/256), thanks to
  @MatthewDriver for the report and measurements).
- Client polling no longer reads the whole client history of the site every
  30 seconds. After the first refresh, a poll reads the online and the blocked
  clients only; a tracked client that went offline keeps its last known data,
  shown as offline. On a site with 14,042 known clients one page of the full
  list took 17 s, against 7.1 s for the online list of 54 clients
  ([#263](https://github.com/bullitt186/ha-omada-open-api/issues/263)).
- On controllers that only list online clients (Omada 5.15, using the v1 clients
  endpoint), blocking a client from Home Assistant no longer makes its *Network
  access* switch unavailable: the switch remembers the block (also across restarts)
  and stays off, so the client can be unblocked from Home Assistant again
  ([#247](https://github.com/bullitt186/ha-omada-open-api/issues/247); thanks
  @ot316 in [#244](https://github.com/bullitt186/ha-omada-open-api/pull/244)).
- On those controllers a blocked client now stays in the client data with its
  block state, read from the site's known-clients list: a client blocked in the
  Omada app, or before Home Assistant was set up, shows as blocked and can be
  unblocked from Home Assistant, and an unblock made in the Omada app while the
  client is offline now shows in Home Assistant. Controllers with the v2 clients
  endpoint make no extra request
  ([#247](https://github.com/bullitt186/ha-omada-open-api/issues/247); thanks
  @ot316 in [#264](https://github.com/bullitt186/ha-omada-open-api/pull/264)).
- When turning a gateway ACL rule switch on or off fails, the error now names
  the controller's reason (error code and message) instead of only the rule, in
  the notification and in the Home Assistant log
  ([#236](https://github.com/bullitt186/ha-omada-open-api/issues/236)).
- Home Assistant 2026.12 no longer logs device metadata deprecation warnings
  for Omada devices and tracked clients (#223, @hmmbob).
- The WAN *internet* binary sensor now turns off when the gateway's online
  detection reports the port offline, for example when the gateway sits behind
  an ISP router whose own line is down. Before, it stayed on as long as the WAN
  connection to that router was up. The *connected* sensor is unchanged
  (#217, thanks to @DevLn).

## [1.12.1] - 2026-11-25

### Fixed

- Controllers with more than 100 sites, and sites with more than 100 devices,
  now show all of them instead of only the first 100 (#186).
- On a site with more than 1,000 clients, selected clients past the first 1,000
  no longer lose their entities (#194).
- The options *Client count sensors*, *Radio utilization sensors*, *Network
  access switch* and *Reconnect button* now take effect; before, they were saved
  but ignored (#184).
- Adding an already configured Fusion gateway now says it is already configured
  instead of showing an "Unknown error" (#195).
- When a Fusion gateway reports its only site under a new ID, the integration
  now polls the current site and keeps the existing entities (#196).
- Mutation testing (`make mutate` and the weekly workflow) no longer fails for a
  module in which mutmut finds nothing to mutate, such as `services.py`, and no
  longer breaks on the tests of the developer scripts.

### Changed

- The configuration flow uses the integration's own API client, and the setup
  code is split into smaller modules; behaviour stays the same.

### Added

- Shared contributor and coding-agent setup from repo-kit: one `AGENTS.md`
  (shared block plus the existing repository rules), the Definition of Done in
  `CONTRIBUTING.md`, a pull request template, architecture decision records in
  `docs/adr/` (ADR-0001 to ADR-0004), `docs/SCOPE.md` with purpose, scope and
  non-goals, and the `PR hygiene` check (repo-kit v2). Feature requests are built
  after the maintainer labels the issue `accepted`; releases follow the repo-kit
  release standard. ADR-0004 records where this repository deliberately differs
  (merge commits for integration branches, `.worktrees/`, its own security workflow
  and fork approval policy).

### Security

- The developer script `scripts/omada_api_inspect.py` now validates TLS
  certificates. Pass `--insecure` to reach a local controller with a
  self-signed certificate (#209).
