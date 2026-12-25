# 0055: Apps and screens get a higher CPU weight than the host's other work

- Status: Proposed
- Date: 2026-12-25

## Context

Plex on the TV froze for a quarter to two thirds of a second several times an hour: its sound ran dry (see [the roadmap](../roadmap.md#next)). 14 of 15 cases came while other work kept the host's CPU busy, one while it was nearly idle. PipeWire already runs realtime, but the players feeding it (Plex, Jellyfin, YouTube, Spotify, RTP Play, dopeIPTV, games) run at normal priority, and every container has the same CPU weight as a background job. Later that evening the app on screen spent 4 to 8 % of the time with something waiting for a CPU (`cpu.pressure`).

## Options

- **Bigger buffers only, per app.** The store does this for Plex. It hides short stalls, but each player needs its own setting, and games cannot buffer.
- **A higher CPU weight** (Docker `CpuShares`) for app and screen containers. [Docker applies it only when CPU is short](https://docs.docker.com/engine/containers/resource_constraints/), and it needs no extra privilege.
- **Nice or realtime limits** (`Ulimits`). They only allow a process to raise its own priority; an app that never asks gains nothing.
- **`SYS_NICE` for every app.** The same gap, and the widest privilege of the four.

## Decision

Proposed: keep the buffers, and give every app container and screen container a higher CPU weight, for all apps alike and with no per-recipe setting. The value comes from the test below.

## Consequences

When CPU is short, the host's other containers get less of it; when it is not, nothing changes. A weight does not help with the stall seen on a nearly idle host. The same number can mean a different weight on another runc version, because the conversion for cgroup v2 [changed](https://www.kubernetes.io/blog/2026/01/30/new-cgroup-v1-to-v2-cpu-conversion-formula/), so check `cpu.weight` and not only the setting.

Before accepting: play the same 5.1 film under the same CPU load, with and without the weight, and compare underruns and `cpu.pressure`. Not measured yet.
