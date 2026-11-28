# Couchdogs client

The Couchdogs app is Moonlight plus a small patch series. Installing and pairing it is in [Get the app](../docs/get-the-app.md); this page is for building it.

## Layout

No Moonlight code lives here. Each folder pins an upstream release (`UPSTREAM`) and holds only our patches and assets, so every upstream fix is one rebase away.

- `moonlight-qt/`: Windows, macOS and Linux, from [moonlight-qt](https://github.com/moonlight-stream/moonlight-qt).
- `moonlight-android/`: Android, from [moonlight-android](https://github.com/moonlight-stream/moonlight-android).
- `scripts/apply.sh <qt|android> <dest-dir>`: clones the pinned release and applies the series. `scripts/apply_test.sh` tests it.

## What the patches change

- **Couchdogs first.** The home page lists Couchdogs servers, then paired hosts and hosts added by hand. Other hosts on the LAN are hidden. With none, it says "Looking for Couchdogs on your network".
- **Straight into the home.** Picking a paired Couchdogs server opens its Couchdogs home, not the app grid ("View all apps" stays in the host's menu). A cold start reopens the last Couchdogs server, once per launch; "Open Couchdogs on start" turns that off.
- **Back to the host page.** Ending or losing a Couchdogs stream returns to the host page with that host selected, never to the app grid, and never reconnects by itself.
- **Beside Moonlight.** Its own name, icons, bundle id (macOS) and settings key (Windows), so it installs next to stock Moonlight. Streams to other hosts behave as in Moonlight.
- **Android:** pairing keeps running while the PIN is typed in another app.

## Builds and releases

CI ([client.yml](../.github/workflows/client.yml)) applies the series, builds each platform with upstream's own build scripts, and attaches these to `client-v*` releases:

- `Couchdogs-windows-x64.zip` (portable, `Couchdogs.exe`)
- `Couchdogs-macos.dmg` (`Couchdogs.app`)
- `Couchdogs-linux-x86_64.AppImage`
- `Couchdogs-android.apk`
- `Couchdogs-client-source.tar.gz`: the exact source of that build (this folder plus both patched upstream trees, submodules included), so the GPL source offer does not depend on this repository staying reachable.

The desktop builds are unsigned. A `workflow_dispatch` run builds everything as a check, with a debug-signed APK.

## Android signing

Release APKs are signed with the owner's key, kept in the repository's `client-signing` environment as four secrets: `ANDROID_KEYSTORE_B64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`. Android refuses an update signed with a different key, so a tag build fails when one is missing rather than publish a debug-signed APK. If the environment has deployment rules, they must allow `client-v*` tags.

## Settings carried over

v0.1.0 used Moonlight's own settings store. On its first start, a desktop Couchdogs with an empty store copies that pairing and settings once, and only reads the old store, so stock Moonlight keeps working and the server sees both apps as one device.

- **macOS and Linux:** copied from stock Moonlight's store.
- **Windows:** v0.1.0 was portable, with settings in `Moonlight Game Streaming Project/Moonlight.ini` beside the exe. Unzip the new build over the old folder (or copy that folder across). A non-portable build falls back to the registry.

## Licence, credit and source

Couchdogs is based on Moonlight (https://moonlight-stream.org) by the Moonlight Game Streaming Project, whose moonlight-qt and moonlight-android are GPLv3. **Modification notice:** these programs are modified versions of moonlight-qt v6.2.0 and moonlight-android v12.2, changed by the Couchdogs project in November 2026 (renamed to Couchdogs, new icons, Couchdogs servers listed first and opened directly, on Android pairing kept running while the PIN is typed in another app). Our patches and assets are GPLv3 too.

- **Source:** this repository, and each `client-v*` release's `Couchdogs-client-source.tar.gz`. Our changes are the patch series in `moonlight-qt/patches/` and `moonlight-android/patches/`; the exact upstream release (repository, tag, commit) is pinned in each `UPSTREAM` file. `bash scripts/apply.sh <qt|android> <dir>` rebuilds the tree CI builds from.
- **In every package:** the GPLv3 text and `NOTICE-Couchdogs.txt`, generated from the `UPSTREAM` pin by `apply.sh` so a pin bump never ships a stale notice. They sit at the Windows zip root, in `Couchdogs.app/Contents/Resources`, in the AppImage's `usr/share/licenses/couchdogs` and in the APK's assets. CI fails a build that lacks them.
- **About screens** credit Moonlight, disclaim the warranty and point at the repository and the source tarball; release notes name the pinned upstream tags.
- **Moonlight's name** stays only in credits and where it names an upstream thing (the Moonlight Internet Hosting Tool, upstream help and privacy pages, `moonlight-stream.org` services).
