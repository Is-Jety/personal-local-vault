import re
import stat
import unicodedata
import zipfile
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..config import Limits, ensure_plain_path
from ..errors import PKVError

CHUNK_BYTES = 1024**2
ZIP_METADATA_BYTES = 64 * CHUNK_BYTES
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|conin\$|conout\$|com[0-9]|lpt[0-9])$")


@dataclass(frozen=True)
class Entry:
    name: str
    size: int
    compressed_size: int
    is_dir: bool = False

    @property
    def suffix(self):
        return PurePosixPath(self.name).suffix.lower()


def _member_parts(name, max_depth):
    parts = name.removesuffix("/").split("/")
    if len(parts) > max_depth:
        raise PKVError("BUDGET_EXCEEDED", "ZIP paths exceed the configured depth limit.")
    keys = []
    for part in parts:
        key = unicodedata.normalize("NFKC", part).casefold()
        if (
            key in ("", ".", "..")
            or key.endswith((" ", "."))
            or any(char in '<>:"/\\|?*' or ord(char) < 32 for char in key)
            or _RESERVED.fullmatch(key.split(".", 1)[0].rstrip())
        ):
            raise PKVError("INVALID_INPUT", "ZIP contains an unsafe or reserved path.")
        keys.append(key)
    return keys


def _reject_unsafe_type(info):
    mode = stat.S_IFMT(info.external_attr >> 16)
    if mode not in (0, stat.S_IFREG, stat.S_IFDIR) or info.external_attr & 0x0400:
        raise PKVError("INVALID_INPUT", "ZIP contains a link, reparse point or special file.")
    if (info.is_dir() and mode == stat.S_IFREG) or (not info.is_dir() and mode == stat.S_IFDIR):
        raise PKVError("INVALID_INPUT", "ZIP member type disagrees with its path.")
    extra = info.extra
    while len(extra) >= 4:
        kind = int.from_bytes(extra[:2], "little")
        length = int.from_bytes(extra[2:4], "little")
        if kind == 0x756E or (kind == 0x000D and length > 12):
            raise PKVError("INVALID_INPUT", "ZIP contains unsupported Unix link metadata.")
        if length > len(extra) - 4:
            raise PKVError("INVALID_INPUT", "ZIP contains malformed member metadata.")
        extra = extra[4 + length:]
    if extra:
        raise PKVError("INVALID_INPUT", "ZIP contains malformed member metadata.")
    if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        raise PKVError("UNSUPPORTED_FORMAT", "ZIP uses encryption or an unsupported compression format.")


class _BoundedZipInput:
    def __init__(self, handle):
        self.handle = handle

    def read(self, size=-1):
        if size < 0:
            position = self.handle.tell()
            size = self.handle.seek(0, 2) - position
            self.handle.seek(position)
        if size > ZIP_METADATA_BYTES:
            raise PKVError("BUDGET_EXCEEDED", "ZIP metadata exceeds the supported read limit.")
        return self.handle.read(size)

    def seek(self, *args):
        return self.handle.seek(*args)

    def tell(self):
        return self.handle.tell()

    def seekable(self):
        return True


class Package:
    """Read an export in place. Member paths are labels only."""

    def __init__(self, path: Path, name: str, limits: Limits, whole: bool = False):
        self.path = path
        self.name = name
        self.limits = limits
        self.whole = whole  # Treat the file as one item, even when it is a package inside, like a Word document.
        self.entries = []
        self.archive = None
        self.stack = ExitStack()

    def __enter__(self):
        try:
            ensure_plain_path(self.path)
            if not self.path.is_file():
                raise PKVError("NOT_FOUND", "The supplied file does not exist.")
            size = self.path.stat().st_size
            if size > self.limits.max_archive_bytes:
                raise PKVError("BUDGET_EXCEEDED", "Input exceeds the configured archive size limit.")
            handle = self.stack.enter_context(self.path.open("rb"))
            if not self.whole and (Path(self.name).suffix.lower() == ".zip" or zipfile.is_zipfile(handle)):
                self.archive = self.stack.enter_context(zipfile.ZipFile(_BoundedZipInput(handle)))
                self.entries = self._inventory()
            else:
                if size > self.limits.max_expanded_bytes:
                    raise PKVError("BUDGET_EXCEEDED", "Input exceeds the configured expanded size limit.")
                self.entries = [Entry(self.name, size, size)]
            return self
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            self.stack.close()
            raise PKVError("INVALID_INPUT", "Cannot read the supplied package or ZIP directory.") from exc
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *exc):
        self.stack.close()

    def _inventory(self):
        infos = self.archive.infolist()
        if len(infos) > self.limits.max_members:
            raise PKVError("BUDGET_EXCEEDED", "ZIP exceeds the configured member limit.")
        total = 0
        prefixes = {}
        members = set()
        entries = []
        for info in infos:
            _reject_unsafe_type(info)
            name = info.orig_filename
            keys = _member_parts(name, self.limits.max_depth)
            raw = name.removesuffix("/").split("/")
            for index in range(1, len(keys) + 1):
                key = tuple(keys[:index])
                identity = (tuple(raw[:index]), index < len(keys) or info.is_dir())
                if prefixes.setdefault(key, identity) != identity:
                    raise PKVError("INVALID_INPUT", "ZIP contains conflicting path spellings or types.")
            if tuple(keys) in members:
                raise PKVError("INVALID_INPUT", "ZIP contains duplicate member paths.")
            members.add(tuple(keys))
            total += info.file_size
            if (
                total > self.limits.max_expanded_bytes
                or info.file_size > max(1, info.compress_size) * self.limits.max_ratio
            ):
                raise PKVError("BUDGET_EXCEEDED", "ZIP exceeds configured expansion limits.")
            if info.is_dir() and info.file_size:
                raise PKVError("INVALID_INPUT", "ZIP directory contains data.")
            entries.append(Entry(name, info.file_size, info.compress_size, info.is_dir()))
        return sorted(entries, key=lambda entry: entry.name)

    def open(self, entry):
        if self.archive is not None:
            return self.archive.open(entry.name)
        return self.path.open("rb")
