# Task 3 report: Qt Couchdogs behaviour patch

## What I did

`client/moonlight-qt/patches/0002-Couchdogs-servers.patch` (made in a scratch checkout from `apply.sh qt` at the pin with 0001 applied, exported with `git format-patch -1`, author João Campos, no Co-Authored-By/generated-by lines; commit message states GPLv3 and credits the Moonlight Game Streaming Project). Upstream files it touches, 17 in all (13 modified, 4 new):

- `app/backend/nvcomputer.{h,cpp}`: `int couchdogs` (in-class 0, so the default-constructed `NvComputer` used for serialized-host comparison is never uninitialized), parsed from serverinfo's `<Couchdogs>` via `parseCouchdogsMarker` (absent, empty, non-numeric, zero or negative = 0 = ordinary host), merged in `update()`, and persisted like the other fields: `SER_COUCHDOGS` load/`serialize()`/`isEqualSerialized()` (so a changed marker also triggers the settings flush).
- `app/backend/computermanager.cpp`: `getComputers()` sorts Couchdogs hosts first, then by name as before. This is the only sort (the host grid and everything else consume the same list).
- `app/gui/computermodel.{h,cpp}`: `CouchdogsRole` (`couchdogs`, the mark) and `UuidRole` (`uuid`; see decisions).
- `app/gui/PcView.qml`: the Couchdogs mark (`res/couchdogs.svg`, installed by the identity patch, bottom-right of the host icon) on Couchdogs hosts; the pair dialog keeps stock Moonlight text for ordinary hosts and shows "Enter %1 on your Couchdogs home or its web page" for Couchdogs hosts; on pairing success for a Couchdogs host it opens the host's "Couchdogs" app instead of the app grid; a `CouchdogsAutoOpen` instance is started once at creation (see decisions for why that is exactly "cold start only").
- New `app/couchdogs/autoopen.h` (header-only, Qt-free): `parseCouchdogsMarker`, `HostView`, `enum class AutoOpen { Wait, Open, GiveUp, Off }`, `decideAutoOpen` exactly per the brief: Off if not enabled / not cold start / already tried / no remembered uuid; Open if the remembered uuid is online, paired and Couchdogs; GiveUp if that host is online but unpaired or not Couchdogs, or 10 s have passed; else Wait.
- New `app/couchdogs/autoopencontroller.{h,cpp}`: `CouchdogsAutoOpen`, a QML type registered in `app/main.cpp`. `start(ComputerManager)` runs the decide loop on each `computerStateChanged` plus a 10 s single-shot timer (an empty or fully offline host list never signals on its own), stops on any non-Wait decision, and on Open emits `openingCouchdogs(name, uuid, launcher)` where the launcher is the very `CliStartStream::Launcher` the CLI `stream <host> <app>` mode uses (uuid as the host identifier, matched by `ComputerSeeker` the same way the CLI matches). `createCouchdogsLauncher(host)` serves the pair-success flow, `computerIndexForUuid(uuid)` resolves the host's grid position fresh at landing time.
- New `app/gui/CouchdogsOpenDialog.qml`: the "Opening Couchdogs on %1" state, a `NavigableMessageDialog` with spinner and Cancel. B maps to Escape (upstream's gamepad key nav) and the dialog's CloseOnEscape covers Esc and Back; the Cancel button covers click; all three land on the host list by deleting the launcher. On `sessionCreated` it pushes the host's own AppView and StreamSegue together (stream end pops to that app grid, Moonlight's normal view); on `failed` (no "Couchdogs" app on the host, or the host stopped answering) it lands on the app grid with the message in the existing error dialog, no retry; `appQuitRequired` reuses Moonlight's own quit confirmation text (declining cancels the open).
- `app/settings/streamingpreferences.{h,cpp}`: `openCouchdogsOnStart` (default on) and `lastCouchdogsUuid` as MEMBER properties with NOTIFY signals, `opencouchdogs`/`lastcouchdogsuuid` keys in reload/save.
- `app/streaming/session.cpp`: the Session constructor remembers `lastCouchdogsUuid` whenever a stream to a Couchdogs host starts (covers all three Session creation sites: GUI app grid, GUI "resume current game", and the CLI/auto-open launcher), by uuid, and never clears it when streaming an ordinary host.
- `app/gui/SettingsView.qml`: the "Open Couchdogs on start" checkbox at the top of Host Settings.
- `app/app.pro`, `app/qml.qrc`: the new files.

In our repo (not the patch): `client/moonlight-qt/tests/autoopen_test.cpp` (plain asserts, all cases from the brief: parseMarker `""`/`"abc"`/`"0"`/`"-1"`/`"1"`/`"2"`, `opensRememberedPairedOnline`, `waitsWhileOffline`, `givesUpAfter10s`, `unpairedDoesNotOpen`, `matchesByUuidNotAddress`, `offWhenDisabled`, `offWhenNotColdStart`, `noSecondAttemptInProcess`, `offWithoutRememberedUuid`, plus online-paired-non-Couchdogs gives up), `client/moonlight-qt/tests/run.sh` (compiles it with plain g++, `-I<tree>/app`, against any applied tree; shellcheck-clean), a matching `linux` job step in `.github/workflows/client.yml` (after apply, before the build deps), and a README line for the test.

## Decisions

- **Where the auto-open starts from.** `PcView.qml`'s `Component.onCompleted` calls `CouchdogsAutoOpen.start()`. PcView is created exactly once per process, and only on the GUI cold start: command-line modes use other initial views, and returning from a stream reuses the existing PcView instance without running `onCompleted`. That is "cold start only" and "never after a stream ends" structurally; a process-wide static (`s_AutoOpenAttempted`) is the belt-and-braces "never twice per process" guard.
- **A dialog, not a stack view page, for the opening state.** A modal `NavigableMessageDialog` (spinner + Cancel) gets B/Esc/Back/click handling for free from Moonlight's own dialog machinery, and cancel is "stay on the host list" literally, because the host list is right there beneath it. The design doc's "Couchdogs tile selected" on the post-stream app grid is not implemented; the grid lands with Moonlight's default selection (first item when a gamepad is connected), which the brief's "Moonlight's normal views" wording covers.
- **Stream end lands on the host's AppView**, pushed together with StreamSegue in one `push([appView, streamSegue])` so only StreamSegue activates, and with `showGames: true` so AppView never runs its direct-launch check when the stream ends (the anti-goal "an auto-open that loops" is then impossible from this path).
- **The index race.** The first version captured the host's grid index when the auto-open decided. mDNS discovery or a rename during the launch window (seconds) would reorder the list and land the stream on the wrong host's grid. The dialog now resolves the index by uuid (`computerIndexForUuid`) at the moment it pushes, so the landing grid is always the right host; that is why ComputerModel also gained a `uuid` role (PcView needs it to identify the freshly paired host).
- **Pair-success launch identifies the host by name** (matched by `ComputerSeeker` exactly like the CLI `stream <host> <app>`), while the auto-open passes the remembered uuid; both are `ComputerSeeker`'s own matching rules.
- **Cancel semantics.** Cancel deletes the launcher (`deleteLater`): its `ComputerSeeker` holds a polling reference on ComputerManager, and a live launcher could still emit `sessionCreated` behind the user's back. A queued `sessionCreated` delivered between the cancel click and the deferred deletion is discarded (with the fresh Session object). One consequence, accepted: cancelling mid-seek leaks one polling reference (stopPollingAsync never runs for it), at most once per process.
- **The quit-another-app flow** (the launcher's `appQuitRequired` when something is already running on the host) reuses Moonlight's confirmation dialog text; accepting keeps the opening state and waits for the session, declining cancels the open. No QuitSegue: in this GUI flow it would leave a stale page on the stack under the landing views.
- **Translations.** Per the controller ruling, no upstream qsTr string was rewritten. New strings are only where the brief needs new text: the pair text for Couchdogs hosts, "Opening Couchdogs on %1", "Open Couchdogs on start", and a duplicated (untranslated) copy of Moonlight's existing quit-confirmation text in the new dialog file.
- **0002 independence from 0001:** no hunk overlaps; the only reference into 0001's territory is the `qrc:/res/couchdogs.svg` mark image (the file 0001's rename created), which the series order guarantees exists and which would at worst render as a broken image if someone applied 0002 alone.

## Commands run and output

```
$ bash client/moonlight-qt/tests/run.sh /home/paseo/.tmp/couchdogs/m8b-t3     (before the header existed)
autoopen_test.cpp:6:10: fatal error: 'couchdogs/autoopen.h' file not found    exit=1   (expected, brief Step 2)
$ bash client/moonlight-qt/tests/run.sh /home/paseo/.tmp/couchdogs/m8b-t3     (after implementing)
autoopen_test: all cases passed                                              exit=0
$ timeout 600 bash client/scripts/apply.sh qt /home/paseo/.tmp/couchdogs/m8b-t3-verify
Applying: Give the app its Couchdogs identity
Applying: Open Couchdogs servers first and straight into the Couchdogs app
$ git -C .../m8b-t3-verify log --oneline -4
e85fd5ae Open Couchdogs servers first and straight into the Couchdogs app
a664da99 Give the app its Couchdogs identity
ef9b9f29 Couchdogs assets
de2467e4 Fix MSI signing            (the pin, v6.2.0)
$ bash client/moonlight-qt/tests/run.sh /home/paseo/.tmp/couchdogs/m8b-t3-verify
autoopen_test: all cases passed
$ diff -r --exclude=.git m8b-t3/app/couchdogs m8b-t3-verify/app/couchdogs && diff .../CouchdogsOpenDialog.qml (both trees)
TREE-MATCH                    (the exported patch round-trips byte for byte)
$ bash client/scripts/apply_test.sh
apply_test: all cases passed
$ uv run --with pyyaml python -c "import yaml; yaml.safe_load(open('.github/workflows/client.yml'))"
YAML-OK
$ uv run --with actionlint-py actionlint .github/workflows/client.yml
ACTIONLINT-CLEAN
$ uv run --with shellcheck-py shellcheck client/moonlight-qt/tests/run.sh client/scripts/apply.sh client/scripts/apply_test.sh
SHELLCHECK-CLEAN
$ qmllint (PySide6 wheel) on PcView.qml, SettingsView.qml, CouchdogsOpenDialog.qml
0 syntax errors; only "unqualified access" warnings of the same class upstream's own QML produces
  (68 on stock PcView.qml, 76 on the patched one: the added dynamic-context lookups)
$ git grep -nIiE '192\.168\.|VM ?102|qm guest|/root/storage|/mnt/storage|RX ?580|Frigate|Retroid|BSP-D8|HDMI 3|flatline|hisense' -- . ':!*.local.md'
(no output)
$ grep -rn "—" <new/changed files>
no matches
```

A note on the toolchain: this container has no system C++ compiler and no root, so `g++` for `run.sh` is a local shim at `/home/paseo/.tmp/couchdogs/tools/bin/g++` that drives the zig toolchain from the PyPI `ziglang` package gcc-style. `run.sh` itself is unchanged and uses plain `g++`, as CI will.

## Verified and not verified

Verified: the whole series (assets + 0001 + 0002) applies cleanly from a fresh clone of the pin, twice (the second tree byte-identical to the development tree for every file 0002 adds or changes); the Qt-free decision logic passes all brief cases under a real C++17 compiler; apply_test, YAML/actionlint, shellcheck; the QML parses (qmllint, zero syntax errors); every C++ change was re-read line by line against v6.2.0's actual headers and call sites (Q_INVOKABLE pointer parameters, signals with QObject* parameters, `ComputerSeeker` matching by uuid, `NvHTTP::getXmlString` returning an empty QString for a missing element, poll-loop applist fetch within the launcher's 10 s app seek). Not verified: no local Qt build exists (same situation as task 2), so the first real compile is the controller's CI dispatch; gamepad B and the dialog behaviour are reasoned from upstream's key-nav code (`B -> Qt::Key_Escape`), not exercised on a TV.

## Concerns

- No Qt build was possible here; CI dispatch by the controller is the real compile check, and the `linux` job has never run yet (task 1's note).
- The pair-success launch matches the host by name (CLI semantics); two hosts sharing a name would match the first `ComputerSeeker` finds. The auto-open path does not have this problem (uuid).
- Cancelling mid-seek leaks one ComputerManager polling reference ( analysed above, once per process at most); the window stays polling until the app quits, which PcView's own inactivity path also causes after a manual cancel of discovery-like flows.
- `stackView.push([appView, streamSegue])` relies on StackView's array form (documented since the Qt Quick Controls 2 versions Moonlight already requires); if it misbehaved, sequential pushes would still be functionally correct because `showGames: true` suppresses AppView's activation side effect, at the cost of a transition animation.
- The Couchdogs mark on offline Couchdogs hosts persists from settings, so an ex-Couchdogs host that is offline keeps the mark until it answers again (same class of staleness as Moonlight's own persisted host fields).
