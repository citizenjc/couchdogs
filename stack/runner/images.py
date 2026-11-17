"""Names of the images Couchdogs itself runs (screen, shell, viewer, ...).

Compose names them `${IMAGE_PREFIX}couchdogs-<x>:${IMAGE_TAG}`; the runner
starts some of them itself, so it builds the same name from the same two
settings (compose passes them in). Unset prefix means the published images;
an empty prefix means local ones (a clone sets IMAGE_PREFIX= and
IMAGE_TAG=local). Store apps (es-de, plex, ...) are not here: their images
come from the store's signed index (ADR 0030) and are started as
`couchdogs-<id>:local` after a pull, or built from the index's cached folder.
"""
from collections.abc import Mapping

DEFAULT_PREFIX = "ghcr.io/citizenjc/"


def core_image(name: str, env: Mapping[str, str]) -> str:
    prefix = env.get("IMAGE_PREFIX", DEFAULT_PREFIX)
    tag = env.get("IMAGE_TAG") or "latest"
    return f"{prefix}couchdogs-{name}:{tag}"
