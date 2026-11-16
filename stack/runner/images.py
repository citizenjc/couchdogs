"""Names of the images Couchdogs itself runs (screen, shell, viewer, ...).

Compose names them `${IMAGE_PREFIX}couchdogs-<x>:${IMAGE_TAG}`; the runner
starts some of them itself, so it builds the same name from the same two
settings (compose passes them in). Unset prefix means the published images;
an empty prefix means local ones (a clone sets IMAGE_PREFIX= and
IMAGE_TAG=local). Store apps (es-de, plex, ...) are not here: they are built
on the host and keep their `couchdogs-<id>:local` names.
"""
from collections.abc import Mapping

DEFAULT_PREFIX = "ghcr.io/citizenjc/"


def core_image(name: str, env: Mapping[str, str]) -> str:
    prefix = env.get("IMAGE_PREFIX", DEFAULT_PREFIX)
    tag = env.get("IMAGE_TAG") or "latest"
    return f"{prefix}couchdogs-{name}:{tag}"
