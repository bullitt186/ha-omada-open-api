# ADR-0006: Home Assistant minimum version follows the tested release

- **Status:** Accepted
- **Date:** 2026-12-14

## Context

`hacs.json` declared Home Assistant 2026.1.0 as the minimum, but nothing tested
that release. The tests run against exactly one Home Assistant version, pinned
through `pytest-homeassistant-custom-component` in `requirements_dev.txt`
(2026.10.4 at the time) and raised by Dependabot. Since 1.12.1,
`binary_sensor.py` imports `homeassistant.components.binary_sensor.const`, which
Home Assistant added in 2026.10.0 (home-assistant/core#182211), and the client
actions import `probatio`, which Home Assistant ships as a dependency in recent
releases. On Home Assistant 2026.8.2 the integration failed to import, while
HACS still offered it there. No CI job runs against an older release.

## Decision

We will declare as the minimum in `hacs.json` the `.0` release of the Home
Assistant version the tests run against (`YYYY.M.0` of the pinned version). A
test (`tests/test_hacs_minimum.py`) compares both, so a pull request that raises
the pinned Home Assistant version also raises the minimum. We do not write
compatibility code for releases older than the minimum.

## Consequences

- HACS only offers the integration to Home Assistant releases the tests cover;
  users on older releases keep their installed version until they update Home
  Assistant.
- A Dependabot pull request that bumps the Home Assistant test pin fails until
  `hacs.json` is raised in the same pull request; such a bump is a maintainer
  decision and gets a changelog entry, because it drops support for older
  Home Assistant releases.
- New Home Assistant APIs can be used as soon as the pinned version has them.

## Alternatives considered

- **Keep an older minimum and add a CI job against that release.** Supports
  more users, but needs a second test environment and compatibility code for
  every moved import; not worth it for a HACS integration whose users mostly
  follow Home Assistant releases.
- **Raise the minimum only when something breaks.** This is what happened
  before: the declared minimum drifted unnoticed because nothing checked it.
