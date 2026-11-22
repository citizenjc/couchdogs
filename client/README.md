# Couchdogs client

The Couchdogs client is Moonlight plus a small patch series (ADR 0040), one folder per upstream. Nothing of Moonlight's code lives here: each folder pins an upstream release (`UPSTREAM`) and holds only our patches and assets, so every upstream fix is one rebase away.

- `moonlight-qt/`: the Windows, macOS and Linux client, built from [moonlight-qt](https://github.com/moonlight-stream/moonlight-qt).
- `moonlight-android/`: the Android client, built from [moonlight-android](https://github.com/moonlight-stream/moonlight-android).
- `scripts/apply.sh <qt|android> <dest-dir>`: clones the pinned release and applies the series; `scripts/apply_test.sh` tests it.

CI ([client.yml](../.github/workflows/client.yml)) applies the series, builds each platform with upstream's own build scripts and attaches the packages to `client-v*` releases: `Couchdogs-windows-x64.zip`, `Couchdogs-macos.dmg`, `Couchdogs-linux-x86_64.AppImage`, `Couchdogs-android.apk`. On macOS the package holds `Couchdogs.app`, with its own bundle id, so it installs beside stock Moonlight instead of replacing it; the Windows zip keeps upstream's `Moonlight.exe`, which unpacks into its own folder and collides with nothing. The desktop builds are unsigned, so each OS warns once on the first open: Windows SmartScreen, "More info" then "Run anyway"; macOS, open Couchdogs.app once, then System Settings, Privacy & Security, "Open Anyway"; Linux, `chmod +x` the AppImage first. The APK is signed with the owner's release key, which lives in the repository's `client-signing` environment (`ANDROID_KEYSTORE_B64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, `ANDROID_KEY_PASSWORD`): Android refuses an update signed with another key, so a tag build fails when one is missing instead of publishing a debug-signed APK. A `workflow_dispatch` run builds the same APK with the debug key, as a check.

A maintainer with no `client-signing` environment yet must create it before the first `client-v*` tag, with those four secrets as the values the keystore was made with; if it has deployment rules, they must allow tags `client-v*`, otherwise the tag build gets no secrets. `workflow_dispatch` needs nothing. While this repository is private, the releases and the LAN page's link to them open only for a signed-in GitHub account, so household devices get the files that way or by hand. Nothing here waits for the repository to go public.

Both upstreams are GPLv3, copyright the Moonlight Game Streaming Project. Our patches and assets are GPLv3 too and credit them, as does every release we publish.
