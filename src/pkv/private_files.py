"""The owner's own shelf in the private archive: every private original, untouched and under its own name.

The names stay in this folder. The vault's cards link to a copy with a random name instead, because an AI may read the
vault, and the name of a private file can give something away.
"""
import shutil

from .config import ensure_plain_path
from .errors import PKVError
from .ingest.storage import atomic_json, check_file, read_json, writer_lock
from .vault_archive import _name

FOLDER = "Private files"


def _paths(config):
    folder, index = config.root / "archive" / FOLDER, config.root / "operations" / "private-files.json"
    ensure_plain_path(folder)
    ensure_plain_path(index)
    return folder, index, read_json(index) if index.is_file() else {}


def _lock(config):
    return writer_lock(config.root / "operations" / "journal" / "private-files.lock")


def keep(config, manifest, blob):
    """Put a copy of an archived private file on the shelf, and check it."""
    with _lock(config):
        folder, index, names = _paths(config)
        batch, sha, size = manifest["batch_id"], manifest["blob_sha256"], manifest["byte_size"]
        if batch in names and (folder / names[batch]).is_file():
            return
        stem, dot, suffix = manifest["original_filename"].rpartition(".")
        stem, suffix = (stem, dot + suffix) if stem else (suffix, "")
        folder.mkdir(parents=True, exist_ok=True)
        name, number = _name(stem, 150) + suffix, 1
        while (folder / name).exists():
            number += 1
            name = f"{_name(stem, 150)} {number}{suffix}"
        shutil.copyfile(blob, folder / name)
        if not check_file(folder / name, sha, size):
            (folder / name).unlink()
            raise PKVError("CONFLICT", "The named copy does not match, so the file was kept in Private Intake.")
        atomic_json(index, {**names, batch: name})


def drop(config, batch):
    with _lock(config):
        folder, index, names = _paths(config)
        name = names.pop(batch, None)
        if name:
            (folder / name).unlink(missing_ok=True)
            atomic_json(index, names)
