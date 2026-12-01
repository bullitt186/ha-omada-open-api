# ADR-0005: Gateway ACL switches through the Open API

- **Status:** Accepted
- **Date:** 2026-12-01

## Context

Users want to enable and disable gateway ACL rules from Home Assistant, for
example to open a firewall rule only on demand (#145). The first proposal used
the controller's web API with a user login. The official Open API covers the
same task without a web login (Omada Open API specification):

| Purpose | Endpoint |
|---|---|
| Config mode of the site (0 = through profiles, 1 = custom) | `GET /openapi/v1/{omadacId}/sites/{siteId}/acls/osg-config-mode` |
| List rules, profile mode | `GET …/sites/{siteId}/acls/osg-acls` |
| Modify one rule, profile mode | `PUT …/sites/{siteId}/acls/osg-acls/{aclId}` (complete rule) |
| List rules, custom mode | `GET …/sites/{siteId}/acls/osg-custom-acls` |
| Enable or disable rules, custom mode | `POST …/sites/{siteId}/acls/gateway-acls/batch-edit` (`ids`, `selectType`, `status`, `log`) |

Some controllers answer a list page with `-1 General error` when it contains a
rule whose stored data lacks fields such as `stateMode` (observed on
controller 6.3.0.45 in #188).

## Decision

We will add one configuration switch per gateway ACL rule, using only the Open
API endpoints above.

- The feature is opt-in through the option `enable_gateway_acl_switches`
  (default off) and needs write access. Without both, no ACL coordinator is
  created and the ACL endpoints are not polled.
- A per-site `OmadaAclCoordinator` polls the rules at
  `acl_scan_interval` (default 60 s, 30–3600 s). Switch state comes only from
  the coordinator, so it follows changes made in the Omada UI.
- To toggle, the integration reads the rule fresh from the controller. In
  profile mode it writes the complete rule back with only `status` changed;
  in custom mode it calls `batch-edit` for that rule and keeps its log status.
- Unreadable rules are skipped: on `-1` the list is read one rule per page.
- Unique IDs use the entry site ID, so they survive the Fusion single-site
  fallback. A rule that disappears makes its switch unavailable; its registry
  entry is kept.

## Consequences

Users get on-demand control of firewall rules without storing a web login.
The option keys `enable_gateway_acl_switches` and `acl_scan_interval` and the
unique ID form `omada_open_api_<site>_acl_<aclId>` become part of the public
interface. Custom mode follows the specification but has not been tested on
hardware yet. Toggling a rule changes the network's firewall; the switches
carry the configuration entity category and appear only on request.

## Alternatives considered

- **Web API with user login** (first proposal in #145): needs a second
  credential and a session that a Fusion login ends; rejected for the Open API
  endpoints.
- **Always-on switches**: would poll the ACL list for every user and expose
  firewall control without being asked for; rejected for opt-in.
- **Writing from cached coordinator data**: would overwrite rule edits made in
  the Omada UI since the last poll; rejected for a fresh read before writing.
