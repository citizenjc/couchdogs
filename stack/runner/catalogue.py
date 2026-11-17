"""Source hashes for the store: which build folder an image came from.

Each build tags its image `couchdogs.source=<hash>`, a SHA-256 over the files
of the app's folder and of the base it is built on. The store compares that
label with the hash of the files in the repo, so a changed pin or Dockerfile
shows as an update even though the recipe's image name stays the same.

The hash covers file names and bytes, not timestamps: rebuilding an unchanged
tree must keep the label, or every restart would offer an update.
"""
import hashlib
from pathlib import Path

from recipes import Recipe

BASE = "base"
DOCKERFILE = "Dockerfile"


def _source_files(folder: Path) -> list[Path]:
    """Regular files under folder, by relative path, without __pycache__.

    __pycache__ is written by tests and by our own helper scripts; it is not
    part of the Docker build context.
    """
    files = []
    for path in folder.rglob("*"):
        rel = path.relative_to(folder)
        if "__pycache__" in rel.parts or not path.is_file():
            continue
        files.append(path)
    return sorted(files, key=lambda p: p.relative_to(folder).as_posix())


def hash_folders(folders: list[tuple[str, Path]]) -> str:
    """SHA-256 over each (name, folder) in order: the source label's scheme.

    The name, not the folder's path, goes into the hash, so a store repo
    that keeps an app in apps/<id>/image computes the label the runner
    computes for images/<id> (ADR 0030).
    """
    digest = hashlib.sha256()
    for name, folder in folders:
        folder = Path(folder)
        for path in _source_files(folder):
            # The folder name is in the hash so moving a file from the base
            # to the app cannot pass as an unchanged tree.
            rel = path.relative_to(folder).as_posix()
            digest.update(f"{name}/{rel}\0".encode())
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _hash(images_dir: Path, builds: tuple[str, ...]) -> str:
    return hash_folders([(build, Path(images_dir) / build) for build in builds])


def source_hash(images_dir: Path, build: str) -> str:
    """Hash of an app's build folder and the base it starts from."""
    return _hash(Path(images_dir), (BASE, build))


def base_hash(images_dir: Path) -> str:
    """Hash of the base folder alone, which is what the base OCI build pins."""
    return _hash(Path(images_dir), (BASE,))


def check_folder(folder: Path, recipe: Recipe) -> str | None:
    """Why this build folder cannot be built, or None when it can.

    The folder is separate from the images: a store app's build folder comes
    from the signed index's cache, not from stack/images/.
    """
    folder = Path(folder)
    if not folder.is_dir():
        return (f"{recipe.id}: build folder {folder.name!r} is missing "
                f"(looked in {folder.parent})")
    if not (folder / DOCKERFILE).is_file():
        return f"{recipe.id}: build folder {folder.name!r} has no {DOCKERFILE}"
    return None


def check_build(images_dir: Path, recipe: Recipe) -> str | None:
    """Why the recipe's build folder cannot be built, or None when it can.

    A recipe without store.build (a digest-pinned registry image) is fine:
    the store pulls it instead of building it.
    """
    store = recipe.store
    if store is None or store.build is None:
        return None
    return check_folder(Path(images_dir) / store.build, recipe)
