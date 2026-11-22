# Couchdogs client for Android (moonlight-android)

A patch series on pinned releases of [moonlight-android](https://github.com/moonlight-stream/moonlight-android) that turns it into the Couchdogs client. `UPSTREAM` records the release: `REPO`, `TAG`, and the exact `COMMIT` the tag must resolve to (the pin is refused if the tag moves). `assets/`, when present, is copied over the cloned tree, then `patches/*.patch` is applied in name order with `git am --3way`.

Build a source tree (CI does the same before every build):

```
../scripts/apply.sh android dest
```

The auto-open decision logic carries no Android calls, so its unit test runs on the JVM against an applied tree (the patch adds the JUnit dependency):

```
cd dest && ./gradlew :app:testNonRootDebugUnitTest
```

## Icons

The launcher icons (all densities), the adaptive-icon foregrounds and the TV banner in `assets/` are rendered from the brand SVGs in `brand/` by `generate-icons.py`:

```
uv run --no-project --with cairosvg python client/moonlight-android/generate-icons.py
```

The legacy icon is `couchdogs-icon.svg`, the adaptive foreground is `couchdogs-mark.svg` on transparency, the TV banner uses `couchdogs-mark-dark.svg`, the mark lit by its blue glow, which `brand/generate.py` made for dark TV home screens, and the badge in the corner of a Couchdogs host's tile in the host grid is the legacy tile again at 32dp. The adaptive icon's background colour is patched to the brand warm white with the identity patch.

## Follow a Moonlight release

Bump `UPSTREAM` to the new `TAG` and its commit, run `../scripts/apply.sh android` against a fresh directory, fix any conflicts the patches hit, then regenerate the series from your fixed tree with `git format-patch` and commit it. When a patch no longer applies, CI fails at that patch and names it; that is the same signal to rebase.

## Licence

moonlight-android is GPLv3, copyright the Moonlight Game Streaming Project. The patches and assets here are derived work and are GPLv3 as well; the releases they produce say so and credit Moonlight.
