# 0047: The base image is Fedora

- Status: Accepted (2026-11-28)
- Date: 2026-11-28

## Context

Every app image and the screen image build on `couchdogs-base`, which needs a
recent Mesa and Gamescope (ADR 0035 patches Fedora's Gamescope).
`stack/images/base/Dockerfile` records why Fedora 45: it is the release of the
Wildlife Firefox image our shell runs on, whose Gamescope passed on the TV.

## Decision

Fedora is the base distribution, pinned by digest; updating it is a deliberate
one-line change in the Dockerfile.

## Consequences

- A Fedora release is supported for about 13 months, so the base needs a
  deliberate bump about once a year.
- Debian stable would last longer, but ships older Mesa and Gamescope.
