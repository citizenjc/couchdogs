# Couchdogs client

The Couchdogs client is Moonlight plus a small patch series (ADR 0040), one folder per upstream. Nothing of Moonlight's code lives here: each folder pins an upstream release (`UPSTREAM`) and holds only our patches and assets, so every upstream fix is one rebase away.

- `moonlight-qt/`: the Windows, macOS and Linux client, built from [moonlight-qt](https://github.com/moonlight-stream/moonlight-qt).
- `moonlight-android/`: the Android client, built from [moonlight-android](https://github.com/moonlight-stream/moonlight-android).
- `scripts/apply.sh <qt|android> <dest-dir>`: clones the pinned release and applies the series; `scripts/apply_test.sh` tests it.

CI ([client.yml](../.github/workflows/client.yml)) applies the series, builds each platform with upstream's own build scripts and attaches the packages to `client-v*` releases: `Couchdogs-windows-x64.zip`, `Couchdogs-macos.dmg`, `Couchdogs-linux-x86_64.AppImage`, `Couchdogs-android.apk`.

Both upstreams are GPLv3, copyright the Moonlight Game Streaming Project. Our patches and assets are GPLv3 too and credit them, as does every release we publish.
