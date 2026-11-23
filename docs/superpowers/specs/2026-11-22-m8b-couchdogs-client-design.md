# M8b: Couchdogs client, a thin fork of Moonlight on every platform

Date: 2026-11-22. Status: draft for the owner. ADR 0040 (supersedes 0039's launcher; 0039's server parts stay).

## Intent

Owner, after the M8 launcher shipped: Android users should open straight into Couchdogs with no manual step, distributed "as an APK from releases like so many other projects". On Android, stock Moonlight cannot be driven into pairing by another app (it makes its own random PIN in its own screen), so a launcher around stock Moonlight always leaves the user tapping inside Moonlight. Owner: "that makes me just want to fork on all platforms. People can still just use moonlight if they'd rather not have another app, and people that don't use moonlight can just use our fork". iOS is out for now (owner OK).

So: one Couchdogs app per platform, built from Moonlight with a small patch, that opens straight into the Couchdogs home. Stock Moonlight keeps working against our server exactly as today.

## Goals

1. One install per device: Windows, macOS, Linux x86_64 (AppImage, also for Steam Deck class handhelds in Steam), Android phone/tablet, Android TV and ARM Android handhelds (one APK).
2. First open: the app's own page lists only Couchdogs servers found on the LAN, with an Add button for any other server or a typed address; picking one pairs with Moonlight's own PIN flow, the PIN entered on any Couchdogs home or the LAN page, as today.
3. Every later open: the app starts the "Couchdogs" app of the remembered server with nothing to click.
4. Leaving a Couchdogs stream (Quit, a lost connection, a failed reconnect) comes back to that page, never to Moonlight's server list or app grid. Hosts added by hand and stream settings still work as in Moonlight.
5. Installs beside stock Moonlight without sharing or clashing with its settings, pairing or app id.
6. Built in this repo's CI from a pinned upstream release, published on GitHub releases, linked from the LAN page.

## Non-goals

- iOS.
- ARM64 Linux (ARM handhelds running Linux): upstream builds no ARM AppImage; added later only if a household device needs it. ARM handhelds on Android use the APK.
- Changing the pairing protocol or the server's pairing (the PIN card, LAN page and `./couchdogs pair` stay).
- New stream features (codecs, input, overlay): everything not listed under "The patch" stays upstream Moonlight.
- Store listings (Play, Microsoft Store, Flathub) and code signing/notarisation on desktop. Android APKs must be signed to install at all, so they are (see Signing).

## Anti-goals

- A patch so large that following a Moonlight release is real work. The patch must stay small and in few files.
- Breaking stock Moonlight against Couchdogs (server unchanged, so nothing should).
- An app that cannot reach non-Couchdogs hosts.
- An auto-open that loops (a stream that fails at once must not restart itself).

## Approaches

1. **Fork everywhere (picked by the owner).** Thin patches on moonlight-qt and moonlight-android. One install, no Moonlight window flash, Moonlight's settings in the same app. Cost: two forks to rebase per upstream release, heavier CI (Qt, FFmpeg, SDL, Android NDK).
2. **Fork Android only, keep the M8 desktop launcher.** One fork, but desktop keeps two installs and the window flash. Not picked.
3. **Small Android app around stock Moonlight.** Leaves pairing inside Moonlight (a manual step). Not picked: that step is the reason for M8b.

## Design

### Where the forks live (my call)

As patch series in this repo, not as forked repositories: `client/moonlight-qt/` and `client/moonlight-android/`, each with `UPSTREAM` (repo URL, release tag, commit), `patches/NNNN-*.patch` (git format-patch, applied with `git am`), `assets/` (icons, names) and a README with credits. CI clones the pinned tag with submodules, applies the patches and builds. This is how the patched Gamescope is kept (ADR 0035): the whole difference from upstream is readable in one folder, and following a release is "bump the tag, `git am`, fix what conflicts". Pins start at the upstream heads checked 2026-11-22 (moonlight-qt `2dc63d1`, moonlight-android `b48494c`), moved to their latest release tags by the builder.

Licence: both upstreams are GPLv3, so the patches and the built apps are GPLv3; each folder carries the licence and the credit, and each release links its exact source (upstream tag + patches).

### Identity

- Name "Couchdogs" in the window title, launcher/app drawer and Android TV row; Couchdogs icons from `brand/` (the launcher's renders reused).
- Desktop: `QCoreApplication` organisation/application names changed so settings, pairing identity and cache live apart from stock Moonlight's.
- Android: own `applicationId` (`org.couchdogs.client`, my call; the namespace only has to be unique and stable, changing it later breaks updates), so it installs beside `com.limelight`. Only the upstream `nonRoot` flavor is built.
- "About" says: "Couchdogs client, based on Moonlight <version> by the Moonlight Game Streaming Project", with links to both.

### The patch (same behaviour on both platforms)

1. **Recognise Couchdogs servers.** When parsing `/serverinfo`, read `<Couchdogs>` (protocol version, present on our server since `49063d3`) into the computer's details. Moonlight already polls serverinfo for every host, so no new requests.
2. **Couchdogs servers only, plus what you added.** Moonlight's host grid becomes the Couchdogs page: it shows Couchdogs servers (with the Couchdogs mark, first), hosts added by hand (Moonlight's Add button stays, any kind of server), and hosts already paired. A non-Couchdogs host found on the LAN and never paired is not shown. With nothing to show, the page says it is looking for Couchdogs on the network and offers Add. (Amended 2026-11-23, owner: "look for couchdogs servers ONLY but would have an add button for people to connect to something else or manually".)
3. **Pair as Moonlight does.** Selecting an unpaired Couchdogs server runs Moonlight's own pairing (its dialog shows a 4-digit PIN). The patch only changes that dialog's text to "Enter <PIN> on your Couchdogs home or its web page". After pairing succeeds, the app opens Couchdogs (step 4) instead of the app grid.
4. **Remember and open.** The app remembers the last Couchdogs server it streamed (by the server's unique id, not its address). On a cold start (not on returning from a stream, not on Android activity recreation), when that server answers and is paired, it starts the server's app named "Couchdogs" at once, the same code path as Moonlight's own "stream <host> <app>" (desktop CLI) and home-screen shortcut (Android `ShortcutTrampoline`). A small "Opening Couchdogs on <name>" state with Cancel (B, Esc, Back, click) shows while it connects; Cancel lands on the host list. If the server does not answer within 10 s (Moonlight's own wake/poll), it lands on the host list with the server shown offline.
5. **Picking a server.** Selecting a paired Couchdogs server starts its "Couchdogs" app directly (same path as step 4), not its app grid; Moonlight's per-host menu keeps "View all apps" for the rare case. Other hosts open their app grid as in Moonlight.
6. **After the stream.** Ending or losing a Couchdogs stream, including a failed reconnect and its error dialog, lands on the Couchdogs page with that server selected, never on its app grid, and never auto-reconnects. Streams to other hosts end as in Moonlight. A setting "Open Couchdogs on start" (default on) turns step 4 off; the page and step 5 stay either way.

Everything else (stream settings, input, codecs, quit/sleep behaviour, Wake-on-LAN, other hosts) is upstream Moonlight, unchanged.

### Android extras

- Same APK on phone, tablet and Android TV (upstream's manifest already has the leanback launcher entry; the TV banner is replaced with a Couchdogs one).
- Moonlight Android's per-app home-screen shortcut keeps working; nothing new is needed for "open straight in" because step 4 is the default.

### Builds and releases

- One workflow `.github/workflows/client.yml`, on tags `client-v*` (and `workflow_dispatch` as a no-upload check). Jobs: Windows (portable zip; upstream's MSI only if cheap), macOS (dmg, Apple silicon), Linux (AppImage, x86_64), Android (one universal APK, release-signed). The builder reuses upstream's own build scripts (`scripts/build-appimage.sh`, `generate-dmg.sh`, `build-arch.bat`/`generate-bundle.bat`, their dependency setup) and Gradle for Android; upstream CI files (`build-*.yml`) are the reference.
- Asset names: `Couchdogs-windows-x64.zip`, `Couchdogs-macos.dmg`, `Couchdogs-linux-x86_64.AppImage`, `Couchdogs-android.apk`. The release body names the upstream versions and links the source.
- Version: `client-vX.Y.Z`, shown in About next to the Moonlight version.
- A patch that no longer applies fails CI at `git am` (that is the "follow a release" signal).
- Releases are built while the repo is still private (owner: it goes public eventually). Until then the release assets download only for a signed-in GitHub account, so household devices get the files that way or by hand; nothing in the plan waits for the repo to go public.

### Signing (Android)

An APK must be signed, and every update must use the same key or Android refuses it. The owner makes the keystore and puts it in a GitHub environment (`client-signing`: keystore as base64 + passwords), like the store's cosign key: it never passes through the agent. `workflow_dispatch` runs without the environment and builds a debug-signed APK as the check. Desktop builds stay unsigned (first-open warning, same text as the launcher README).

### What goes away

The M8 Python launcher (`client/launcher/`, `.github/workflows/launcher.yml`) is removed in the same milestone; `launcher-v0.1.0` stays as an old release. The LAN page "Get the app" points at the client release (`LAUNCHER_RELEASES_URL` renamed `CLIENT_RELEASES_URL`, default the repo's latest release) and gains the Android APK; phones no longer get the "Create shortcut" tip. Server parts of ADR 0039 (mDNS, `<Couchdogs>`) stay as they are.

## What changes where

- `client/moonlight-qt/`, `client/moonlight-android/` (new): pins, patches, assets, READMEs.
- `.github/workflows/client.yml` (new); `launcher.yml` and `client/launcher/` removed.
- `stack/web`: "Get the app" for the client (desktop + Android), env rename in compose.
- Docs: ADR 0040, ADR 0039 marked superseded in part, README (credits, getting the app), architecture, roadmap M8b, `docs/upstream.md` (both forks: what we would offer upstream, e.g. reading unknown serverinfo elements is not needed upstream; nothing to offer is fine).

## Left to the builder

- Exact files touched in each upstream and how the patches are cut (aim: few files, one patch per behaviour above).
- How the "Opening Couchdogs" state looks inside each UI (Qt Quick and Android views), within the copy above.
- Where "remember the last Couchdogs server" is stored (each app's own settings store).
- Whether the Windows build is MSI, zip or both.
- Upstream release tags to pin, and Qt/NDK versions (follow upstream's CI).

## Checks that need the owner

- Android phone: install APK, first open lists the server, pair with the PIN on the TV, then every open goes straight in; stock Moonlight on the same phone still works.
- Android TV (if one is around): app in the TV row, pad only.
- Laptop (macOS): same as the launcher check.
- Handheld (owner: ARM, Android): the APK, pad only.
- The owner creates the Android signing key and the `client-signing` environment before the first `client-v*` tag.
