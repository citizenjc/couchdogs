import pytest

import catalogue
import recipes


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def build_folders(tmp_path):
    write(tmp_path / "base" / "Dockerfile", "FROM fedora\n")
    write(tmp_path / "base" / "entrypoint.sh", "exec \"$@\"\n")
    write(tmp_path / "app" / "Dockerfile", "FROM couchdogs-base:local\n")
    write(tmp_path / "app" / "start.sh", "run\n")


def test_source_hash_is_stable(tmp_path):
    build_folders(tmp_path)
    first = catalogue.source_hash(tmp_path, "app")
    assert catalogue.source_hash(tmp_path, "app") == first


def test_source_hash_follows_both_folders(tmp_path):
    build_folders(tmp_path)
    first = catalogue.source_hash(tmp_path, "app")
    write(tmp_path / "base" / "Dockerfile", "FROM fedora:41\n")
    second = catalogue.source_hash(tmp_path, "app")
    assert second != first
    write(tmp_path / "app" / "start.sh", "run --fast\n")
    assert catalogue.source_hash(tmp_path, "app") not in (first, second)


def test_source_hash_ignores_other_folders(tmp_path):
    build_folders(tmp_path)
    first = catalogue.source_hash(tmp_path, "app")
    write(tmp_path / "other" / "Dockerfile", "FROM elsewhere\n")
    assert catalogue.source_hash(tmp_path, "app") == first


def test_source_hash_ignores_pycache(tmp_path):
    build_folders(tmp_path)
    first = catalogue.source_hash(tmp_path, "app")
    write(tmp_path / "app" / "__pycache__" / "start.cpython-312.pyc", "junk")
    assert catalogue.source_hash(tmp_path, "app") == first


def test_base_hash_follows_only_base(tmp_path):
    build_folders(tmp_path)
    first = catalogue.base_hash(tmp_path)
    write(tmp_path / "app" / "start.sh", "run --fast\n")
    assert catalogue.base_hash(tmp_path) == first
    write(tmp_path / "base" / "Dockerfile", "FROM fedora:41\n")
    assert catalogue.base_hash(tmp_path) != first


def recipe(build="app"):
    return recipes.parse_recipe(
        f"""\
id: app
title: App
image: couchdogs-{build}:local
mem_limit: 1g
store: {{about: "x", kind: play, size: 1g, build: {build}}}
""",
        "app.yaml")


def test_check_build_accepts_a_folder_with_a_dockerfile(tmp_path):
    build_folders(tmp_path)
    assert catalogue.check_build(tmp_path, recipe()) is None


def test_check_build_reports_a_missing_folder(tmp_path):
    build_folders(tmp_path)
    error = catalogue.check_build(tmp_path, recipe("gone"))
    assert error is not None and "gone" in error and "missing" in error


def test_check_build_reports_a_folder_without_a_dockerfile(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "start.sh").write_text("run\n")
    error = catalogue.check_build(tmp_path, recipe())
    assert error is not None and "Dockerfile" in error


def test_check_build_ignores_a_recipe_without_a_build(tmp_path):
    r = recipes.parse_recipe(
        """\
id: app
title: App
image: ghcr.io/x/y@sha256:""" + "a" * 64 + """
mem_limit: 1g
store: {about: "x", kind: watch, size: 1g}
""",
        "app.yaml")
    assert catalogue.check_build(tmp_path, r) is None


def test_hash_folders_matches_source_hash(tmp_path):
    # The host's images carry source_hash labels; a store repo that lays the
    # same files out elsewhere must compute the same label.
    build_folders(tmp_path)
    other = tmp_path / "elsewhere" / "image"
    write(other / "Dockerfile", "FROM couchdogs-base:local\n")
    write(other / "start.sh", "run\n")
    assert catalogue.hash_folders([("base", tmp_path / "base"), ("app", other)]) == \
        catalogue.source_hash(tmp_path, "app")
    assert catalogue.hash_folders([("base", tmp_path / "base")]) == catalogue.base_hash(tmp_path)


def test_hash_folders_names_count(tmp_path):
    build_folders(tmp_path)
    assert catalogue.hash_folders([("base", tmp_path / "base"), ("other", tmp_path / "app")]) != \
        catalogue.source_hash(tmp_path, "app")
