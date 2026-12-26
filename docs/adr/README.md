# Architecture decision records

Decisions that shape this repository, one file each: `NNNN-kebab-case-title.md`,
numbered in order, written from `template.md`. When to write one: `AGENTS.md`.

- An *Accepted* ADR is binding. To change it, add a new ADR and set the old
  one's status to `Superseded by ADR-NNNN`; never rewrite an accepted decision.
- Agents and people write ADRs the same way, in the pull request that implements
  the decision. Merging the pull request accepts the ADR.
- Every ADR is listed in the table below (PR hygiene checks this).

| ADR | Title | Status |
|---|---|---|
| [0001](0001-record-architecture-decisions.md) | Record architecture decisions | Accepted |
| [0002](0002-shared-polling-through-data-update-coordinators.md) | Shared polling through DataUpdateCoordinator classes | Accepted |
| [0003](0003-release-from-a-tag-that-matches-the-manifest.md) | Release from a tag that matches the manifest | Accepted |
| [0004](0004-repository-exceptions-to-the-shared-workflow.md) | Repository exceptions to the shared workflow | Accepted |
| [0005](0005-gateway-acl-switches-through-the-open-api.md) | Gateway ACL switches through the Open API | Accepted |
| [0006](0006-home-assistant-minimum-version-follows-the-tested-release.md) | Home Assistant minimum version follows the tested release | Accepted |
| [0007](0007-direction-a-reliable-core.md) | Direction: a reliable core before more breadth | Accepted |
| [0008](0008-ssid-password-sensors.md) | Opt-in SSID password sensors and QR images | Accepted |
