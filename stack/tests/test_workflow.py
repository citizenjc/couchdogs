import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github/workflows/images.yml"
IMAGES = {"screen", "viewer", "shell", "runner", "padd", "server"}


def load():
    return yaml.safe_load(WORKFLOW.read_text())


def test_matrix_has_every_image():
    wf = load()
    names = {e["name"] for e in wf["jobs"]["images"]["strategy"]["matrix"]["include"]}
    assert names == IMAGES
    assert wf["jobs"]["images"]["needs"] == "base"


def test_runs_on_release_tags_and_dispatch():
    on = load()[True]  # yaml reads the key `on` as True
    assert on["push"]["tags"] == ["v*"]
    assert "workflow_dispatch" in on


def test_packages_write():
    jobs = load()["jobs"]
    for job in ("base", "images"):
        assert jobs[job]["permissions"]["packages"] == "write"


def test_every_action_pinned_by_sha():
    uses = re.findall(r"uses:\s*(\S+)", WORKFLOW.read_text())
    assert uses
    for u in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u), u


def test_screen_and_viewer_get_the_base_context():
    text = WORKFLOW.read_text()
    inc = {e["name"]: e for e in load()["jobs"]["images"]["strategy"]["matrix"]["include"]}
    assert inc["screen"]["needs_base"] and inc["viewer"]["needs_base"]
    assert not any(inc[n].get("needs_base") for n in ("shell", "runner", "padd", "server"))
    assert "couchdogs-base:local=docker-image://${{ env.REGISTRY }}" in text or (
        "couchdogs-base:local=docker-image://{0}/couchdogs-base:{1}" in text
    )


def test_contexts_match_compose_build():
    build = yaml.safe_load((REPO / "stack/compose.build.yml").read_text())["services"]
    inc = {e["name"]: e for e in load()["jobs"]["images"]["strategy"]["matrix"]["include"]}
    for name, entry in inc.items():
        b = build[f"{name}-image"]["build"]
        ctx = b if isinstance(b, str) else b["context"]
        assert entry["context"] == "stack/" + ctx.removeprefix("./").rstrip("/") or (
            entry["context"] == "stack" and ctx == "."
        ), name
        df = b.get("dockerfile") if isinstance(b, dict) else None
        assert entry.get("file") == (f"{entry['context']}/{df}" if df else None), name
    assert inc["shell"]["hooks"] is True


def test_dispatch_base_layout_is_tagged_and_referenced_by_tag():
    text = WORKFLOW.read_text()
    assert "type=oci,tar=false,name=couchdogs-base:dispatch" in text
    assert "base-oci:dispatch" in text


def test_every_built_image_is_checked_for_its_notice():
    # ADR 0045: the base and every core image are run after the build and
    # must carry the generated notice. The images not built on the base take
    # the tool through the same `hooks` context as the shell.
    text = WORKFLOW.read_text()
    assert text.count("Check the third-party notice (ADR 0045)") == 2
    assert text.count("/usr/share/licenses/couchdogs/THIRD-PARTY.md") == 2
    assert "load: ${{ github.event_name != 'push' }}" in text
    inc = {e["name"]: e for e in load()["jobs"]["images"]["strategy"]["matrix"]["include"]}
    for name in ("shell", "runner", "padd", "server"):
        assert inc[name].get("hooks") is True, name


def test_latest_not_for_prerelease_tags():
    text = WORKFLOW.read_text()
    lines = [ln for ln in text.splitlines() if "value=latest" in ln]
    assert len(lines) == 2
    for ln in lines:
        assert "!contains(github.ref_name, '-')" in ln
