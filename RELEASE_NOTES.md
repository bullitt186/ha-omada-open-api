## What's Changed in v1.13.0b2

> **Beta release:** HACS offers this version only when beta versions are
> enabled for this repository. Please report problems before the stable
> release.

This release adds optional switches that turn gateway ACL rules on and off,
and fixes the WAN internet sensor and a Home Assistant 2026.12 deprecation
warning.

### New

- **Gateway ACL rule switches** (#145). Turn individual gateway ACL rules on
  and off from Home Assistant, for example to open a firewall rule only when
  you need it. The switches are off by default: enable **Options → Gateway
  Entity Settings → Gateway ACL rule switches**. They need API credentials
  with write access and work with both ACL modes of the controller (through
  profiles and custom). The rule list is polled every 60 seconds by default;
  change it under **Options → Update Intervals**. Thanks to @Ayuus (#188) and
  @Bjoern3003 (#226).

### Fixes

- **Clearer error when an ACL switch cannot change a rule** (#236, new in
  b2). The message now names the controller's reason, for example its error
  code, in the notification and in the log. If switching a rule fails for
  you, please report that message.
- **WAN internet sensor** (#217). The sensor now turns off when the gateway's
  online detection reports the port offline, for example when the gateway sits
  behind an ISP router whose own line is down. Before, it stayed on as long as
  the connection to that router was up. Thanks to @DevLn.
- **Home Assistant 2026.12** (#223). Home Assistant no longer logs device
  metadata deprecation warnings for Omada devices and tracked clients. Thanks
  to @hmmbob.

### Under the hood

- Many new tests for the configuration and options flows, the buttons, client
  data and platform setup; they check behaviour, not only that code runs.
- CI and dependency updates.

### Upgrade notes

None. The ACL switches stay off until you enable them. Rules the controller
cannot return through the Open API are skipped; opening such a rule in the
Omada UI and saving it once without changes makes it available.

### Full changelog

[CHANGELOG.md](https://github.com/bullitt186/ha-omada-open-api/blob/v1.13.0b2/CHANGELOG.md)
· [Compare v1.12.1...v1.13.0b2](https://github.com/bullitt186/ha-omada-open-api/compare/v1.12.1...v1.13.0b2)
