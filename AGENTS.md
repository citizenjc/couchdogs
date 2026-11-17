# AGENTS.md

Couchdogs: a living-room console (Shield / Fire TV replacement) built from good parts (Gamescope, Servo, Wolf's protocol code, inputtino, the Wildlife app images), each credited (ADR 0011). Read [README.md](README.md) and [docs/architecture.md](docs/architecture.md) before changing anything. Private setup (the real host, its prototype, where gitignored files live) is in `AGENTS.local.md` (gitignored). **Read it first if it exists.**

## Ground rules

1. **Built from good parts, credit upstream.** Pick each part on merit (ADR 0011). Prefer consuming a project unmodified; code copied in keeps its licence, a pinned origin and a credit (file header and README). A fix that would help that project's other users is offered upstream (see [docs/upstream.md](docs/upstream.md)). Bringing in or replacing a major part needs an ADR in `docs/decisions/`.
2. **Decisions are recorded.** Anything that picks between real alternatives gets an ADR (`docs/decisions/NNNN-title.md`, status Proposed / Accepted / Superseded). Do not silently reverse an Accepted ADR.
3. **Docs move with code.** If a change alters behaviour, architecture or setup, update the matching doc in the same commit.
4. **No secrets in the repo.** No tokens, passwords, camera or stream URLs, SSH keys. Use placeholders and say where the real value lives.
5. **No host details in tracked files.** This repo will be public. The owner's hardware, services, VM ids, paths and devices live in `AGENTS.local.md`, which is also the entry point for any other gitignored file (larger private files go in `local/`). Tracked files say "the host" and point there; scripts that need real values get a committed `*.example` beside the gitignored file.
6. **Upstream contact is outward-facing.** Never open issues or PRs on games-on-whales repos, or post anywhere public, without the owner's explicit OK. Drafts can live in `docs/upstream-drafts/`.

## Docs: lean

- A doc exists only if someone doing a task would open it. Say each thing in one place and link to it.
- ADRs are short (about 15 lines): context, decision, consequences. Only for choices someone might reasonably reverse.
- Prefer updating an existing doc over adding a new one.

## Flow for a change

1. **Understand first.** For a bug, find the root cause with evidence (logs, event recordings, measurements) before changing anything. Several prototype bugs looked like one thing and were another (the Dolphin pane was a fullscreen fight, not a missing window rule).
2. **Decide in writing** when there are real alternatives (ADR).
3. **Dry run, then change one thing**, with a backup of anything edited.
4. **Verify on the real thing** (TV, controller, logs), not only by reading code. Say plainly what was verified and what was not.
5. **Commit small**, with a message that says why, docs in the same commit.

## Working on the real host (CRITICAL)

The prototype runs on the owner's home server, which also runs other services the household depends on. A bad command there freezes the whole house.

- **Bound every command.** Use `timeout` on anything remote; never run unbounded loops or `yes | ...` on a host.
- **Dry run first.** Scripts that change state default to `DRY=1`, print what they would do, and need `DRY=0` to act. Use `set -euo pipefail`, fixed literal paths, and verify with counts.
- **Never delete user data** (ROMs, media, saves). Back up config files before editing (`file.before-<change>`).
- **Nothing loose in a home or root folder on a host.** A backup goes beside the file it backs up (`file.before-<change>`) or in `~/backups/<topic>/`. Scratch (build contexts, logs, test folders) goes in one folder per task, `~/.cache/couchdogs/work/<task>/`, and the script that made it removes it when the task ends, keeping only what a rollback needs. Record anything left on purpose in `AGENTS.local.md` with the date it can go.
- **Container data lives in the host's container data directory** (see `AGENTS.local.md`), not in host `/etc`.
- **Apps rewrite their own config on exit** (Dolphin, ES-DE). Edit their config only while they are not running (`pgrep -x <name>`, not `pgrep -f`).
- **Memory is shared** with everything else on the host: every container Couchdogs starts needs a memory limit.

## Style

- Plain, direct writing in docs. No em dashes.
- Shell: bash, `set -euo pipefail`, shellcheck-clean.
- Explain *why* in comments where the reason is not obvious from the code (most of this project's bugs were non-obvious interactions).
