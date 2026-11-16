from images import core_image


def test_default_is_the_published_latest():
    assert core_image("screen", {}) == "ghcr.io/citizenjc/couchdogs-screen:latest"


def test_empty_prefix_and_local_tag_name_a_local_image():
    env = {"IMAGE_PREFIX": "", "IMAGE_TAG": "local"}
    assert core_image("screen", env) == "couchdogs-screen:local"


def test_tag_alone_keeps_the_default_prefix():
    assert core_image("screen", {"IMAGE_TAG": "1.2.0"}) == "ghcr.io/citizenjc/couchdogs-screen:1.2.0"


def test_empty_tag_means_latest():
    assert core_image("shell", {"IMAGE_TAG": ""}) == "ghcr.io/citizenjc/couchdogs-shell:latest"
