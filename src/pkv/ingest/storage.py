import hashlib
import os
import shutil
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from ..config import ensure_plain_path
from ..encoding import canonical, decode_json
from ..errors import PKVError
from .package import CHUNK_BYTES


def read_json(path):
    ensure_plain_path(path)
    try:
        with path.open("rb") as handle:
            return decode_json(handle.read())
    except (ValueError, RecursionError) as exc:
        raise PKVError("CONFLICT", "A stored JSON record failed integrity checks.") from exc


def _fsync_directory(path):
    if os.name == "posix":
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def _replace(staged, path):
    """Obsidian or a virus scanner can hold a file open for a moment on Windows, so try for five seconds."""
    for attempt in range(50):
        try:
            os.replace(staged, path)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 49:
                raise
            time.sleep(0.1)


def atomic_bytes(path, data):
    ensure_plain_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pkv-", delete=False) as handle:
            staged = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _replace(staged, path)
        _fsync_directory(path.parent)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def atomic_json(path, data):
    atomic_bytes(path, canonical(data) + b"\n")


# Seconds to wait for another writer. The MCP server raises this so that several AIs can file at once.
LOCK_WAIT = 0


def _locked(handle):
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


@contextmanager
def writer_lock(path, wait=None):
    ensure_plain_path(path)
    deadline = time.monotonic() + (LOCK_WAIT if wait is None else wait)
    with path.open("a+b") as handle:
        while not _locked(handle):
            if time.monotonic() >= deadline:
                raise PKVError("CONFLICT", "The private archive already has an active writer.")
            time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def hash_stream(handle, max_bytes, output=None):
    fingerprint = hashlib.sha256()
    size = 0
    while block := handle.read(CHUNK_BYTES):
        size += len(block)
        if size > max_bytes:
            raise PKVError("BUDGET_EXCEEDED", "A streamed file exceeded its permitted size.")
        fingerprint.update(block)
        if output is not None:
            output.write(block)
    return fingerprint.hexdigest(), size


def check_file(path, expected_sha, expected_size):
    ensure_plain_path(path)
    try:
        with path.open("rb") as handle:
            sha, size = hash_stream(handle, expected_size)
    except (FileNotFoundError, PKVError):
        return False
    return sha == expected_sha and size == expected_size


def _fingerprint(info):
    # Windows stat and fstat can return different timestamp fields for the same handle.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def stage_blob(source, blob_root, max_bytes):
    ensure_plain_path(source)
    ensure_plain_path(blob_root)
    if not source.is_file():
        raise PKVError("NOT_FOUND", "The supplied inbox file does not exist.")
    staged = None
    warnings = []
    try:
        with source.open("rb") as handle:
            before = os.fstat(handle.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise PKVError("INVALID_INPUT", "The supplied input is not a regular file.")
            if before.st_size > max_bytes:
                raise PKVError("BUDGET_EXCEEDED", "Input exceeds its configured size limit.")
            # Hash before staging so audited duplicates need no temporary full copy.
            sha, size = hash_stream(handle, max_bytes)
            if size != before.st_size or _fingerprint(before) != _fingerprint(source.stat()):
                raise PKVError("CONFLICT", "The inbox file changed during intake.")
            target = blob_root / sha[:2] / sha
            ensure_plain_path(target)
            if target.exists():
                if not check_file(target, sha, size):
                    raise PKVError("CONFLICT", "The existing content-addressed blob failed verification.")
                return target, sha, size, warnings
            free = shutil.disk_usage(blob_root).free
            if before.st_size > free:
                raise PKVError("BUDGET_EXCEEDED", "Insufficient disk space for the original package.")
            if before.st_size > free * 0.7:
                warnings.append("The original package alone exceeds 70% of available space.")
            with tempfile.NamedTemporaryFile(dir=blob_root, prefix=".pkv-", delete=False) as output:
                staged = Path(output.name)
                handle.seek(0)
                copied = hash_stream(handle, max_bytes, output)
                output.flush()
                os.fsync(output.fileno())
            if copied != (sha, size) or _fingerprint(before) != _fingerprint(source.stat()):
                raise PKVError("CONFLICT", "The inbox file changed during intake.")
        if not check_file(staged, sha, size):
            raise PKVError("CONFLICT", "Staged bytes failed verification.")
        target.parent.mkdir(exist_ok=True)
        os.replace(staged, target)
        _fsync_directory(target.parent)
        return target, sha, size, warnings
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def append_jsonl(path, value):
    ensure_plain_path(path)
    with path.open("ab") as handle:
        handle.write(canonical(value) + b"\n")
        handle.flush()
        os.fsync(handle.fileno())
