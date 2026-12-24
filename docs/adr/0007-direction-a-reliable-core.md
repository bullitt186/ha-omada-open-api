# ADR-0007: Direction: a reliable core before more breadth

- **Status:** Accepted
- **Date:** 2026-12-24

## Context

`docs/SCOPE.md` named no direction and left everything not listed open. Requests came in for cameras, credentials in entities,
settings for single setups and more control, while reported bugs were open. Much of it needs devices the maintainer cannot test.

## Decision

We will put reliability, compatibility and simple setup of the existing monitoring and switches first. Cameras, administration of
the controller, further credentials in entities and settings for single setups are out of scope.

## Consequences

Some useful requests get a no. What was accepted before (#250, #257) stays accepted. New entities have to show that many users
need them.

## Alternatives considered

- More control, up to replacing the controller's own interface: a benefit for few, with much more upkeep and risk.
- Everything the API offers: grows fastest and cannot be tested.
