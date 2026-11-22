# Couchdogs client for desktop (moonlight-qt)

A patch series on pinned releases of [moonlight-qt](https://github.com/moonlight-stream/moonlight-qt) that turns it into the Couchdogs client. `UPSTREAM` records the release: `REPO`, `TAG`, and the exact `COMMIT` the tag must resolve to (the pin is refused if the tag moves). `assets/`, when present, is copied over the cloned tree and committed, then `patches/*.patch` is applied in name order with `git am --3way` (the commit is why a patch may rename or delete a file an asset replaced).

Build a source tree (CI does the same before every build):

```
../scripts/apply.sh qt dest
```

The auto-open decision logic carries no Qt, so its unit test builds against any applied tree with a plain C++ compiler:

```
tests/run.sh dest
```

## Follow a Moonlight release

Bump `UPSTREAM` to the new `TAG` and its commit, run `../scripts/apply.sh qt` against a fresh directory, fix any conflicts the patches hit, then regenerate the series from your fixed tree with `git format-patch` and commit it. When a patch no longer applies, CI fails at that patch and names it; that is the same signal to rebase.

## Licence

moonlight-qt is GPLv3, copyright the Moonlight Game Streaming Project. The patches and assets here are derived work and are GPLv3 as well; the releases they produce say so and credit Moonlight.
