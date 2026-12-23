"""Readable owner copies of archived conversations, linked from vault notes.

Files have random names and stay in the archive. The search index and MCP server
remove these links, so models never receive them.
"""
import os
import re
import secrets
import shutil
from pathlib import PurePath

from .config import ensure_plain_path
from .encoding import digest
from .errors import PKVError
from .ingest.storage import atomic_bytes, atomic_json, read_json, writer_lock
from .vault_archive import MARK, VaultArchive

# Only kinds of file that open in a viewer. Programs and scripts never get a link.
_OPENS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".pdf", ".mp3", ".wav", ".m4a", ".mp4", ".mov", ".xlsx", ".pptx", ".epub"}
TOKEN = re.compile(r"[0-9a-f]{32}(?:\.[a-z0-9]{3,4})?")
_FILE_LINK = re.compile(r"\\?\[[^\]\n]*\]\(<?file:[^)\n]*\)?", re.I)
_FILE_URL = re.compile(r"\bfile:/[^\s)>]*", re.I)
_PATH = re.compile(r"\S*archive[\\/]+originals[\\/]+\S*", re.I)
_CARD_LINK = re.compile(r"\[([^\]\n]*)\]\([^)\s]*\d\d-Sources/[^)\s]*\)")
_LINK_LINE = re.compile(r"^- \\?\[[^\]\n]*\]\(<?file:[^)\n]*\)?[ \t]*\n?", re.M | re.I)
_BATCH = re.compile(r"^- Archive batch:.*\n?", re.M)


def agent_text(body):
    """Remove archive references from text that a model or search index will see."""
    body = _LINK_LINE.sub("", _BATCH.sub("", body))
    for pattern in (_FILE_LINK, _FILE_URL, _PATH):
        body = pattern.sub("", body)
    return _CARD_LINK.sub(r"\1", body)


def can_open(name):
    return PurePath(name).suffix.lower() in _OPENS


class Originals:
    def __init__(self, config):
        self.directory = config.root / "archive" / "originals"
        self.index_path = self.directory / "index.json"
        self.lock = config.root / "operations" / "journal" / "originals.lock"
        self.open = VaultArchive(config)  # What came through Shared Intake is kept in the vault itself.
        ensure_plain_path(self.directory)
        self.index = read_json(self.index_path) if self.index_path.is_file() else {}

    @staticmethod
    def _key(source, revision, message):
        return digest(["original", source, revision, message])

    def _url(self, token):
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise PKVError("CONFLICT", "The index of readable originals is damaged.")
        if "." in token and token[32:] not in _OPENS:
            raise PKVError("CONFLICT", "The index of readable originals is damaged.")
        path = self.directory / (token if "." in token else token + ".txt")
        ensure_plain_path(path)
        return path.as_uri() if path.is_file() else None

    def link(self, source, revision, message=None):
        """Return a link when a readable copy exists: in the vault if the owner shared it, else in the private archive."""
        shared = self.open.source(source)
        if shared:
            return shared
        return self._private_link(source, revision, message)

    def _private_link(self, source, revision, message=None):
        token = self.index.get(self._key(source, revision, message))
        return self._url(token) if token is not None else None

    def owns(self, url):
        if url.startswith(MARK):
            return self.open.owns(url)
        token = url.rsplit("/", 1)[-1].removesuffix(".txt")
        return bool(TOKEN.fullmatch(token)) and self._url(token) == url

    def ensure(self, record, message=None, *, file=None, private=False):
        source, revision = record["source_id"], record["revision_id"]
        shared = self.open.source(source)
        if shared and not private:
            return shared
        self.directory.mkdir(parents=True, exist_ok=True)
        with writer_lock(self.lock):
            self.index = read_json(self.index_path) if self.index_path.is_file() else {}
            existing = self._private_link(source, revision, message)
            if existing:
                return existing
            text = _render(record, message)
            key = self._key(source, revision, message)
            token = self.index.get(key) or secrets.token_hex(16)
            suffix = PurePath(file[1]).suffix.lower() if file else ""
            if suffix in _OPENS:
                token = token[:32] + suffix
                shutil.copyfile(file[0], self.directory / token)
            else:
                atomic_bytes(self.directory / (token + ".txt"), text.replace("\n", os.linesep).encode("utf-8"))
            self.index[key] = token
            atomic_json(self.index_path, self.index)
        return self._private_link(source, revision, message)

    def forget(self, record):
        """Delete every readable copy of one original from the private archive."""
        with writer_lock(self.lock):
            self.index = read_json(self.index_path) if self.index_path.is_file() else {}
            for message in (None, *(message["message_id"] for message in record["messages"])):
                token = self.index.pop(self._key(record["source_id"], record["revision_id"], message), None)
                if token is not None:
                    self._url(token)  # Refuses a damaged index.
                    (self.directory / (token if "." in token else token + ".txt")).unlink(missing_ok=True)
            atomic_json(self.index_path, self.index)

    def private_file_link(self, sha):
        """The link that notes may still hold to a copy of this file in the private archive."""
        token = self.index.get(digest(["original-file", sha]))
        return self._url(token) if token is not None else None

    def private_links(self, record):
        """Every link that notes may still hold to a copy of this original in the private archive."""
        found = [self._private_link(record["source_id"], record["revision_id"], message)
                 for message in (None, *(message["message_id"] for message in record["messages"]))]
        return [url for url in found if url]

    def ensure_file(self, sha, name, archive):
        """Return a link to a copy of one archived file, such as a book. The stored original is never opened itself."""
        suffix = PurePath(name).suffix.lower()
        if suffix not in _OPENS:
            raise PKVError("UNSUPPORTED_FORMAT", "This kind of file does not get a link.")
        shared = self.open.file(sha)
        if shared:
            return shared
        self.directory.mkdir(parents=True, exist_ok=True)
        with writer_lock(self.lock):
            self.index = read_json(self.index_path) if self.index_path.is_file() else {}
            key = digest(["original-file", sha])
            existing = self._url(self.index[key]) if key in self.index else None
            if existing:
                return existing
            token = self.index.get(key) or secrets.token_hex(16) + suffix
            shutil.copyfile(archive.blobs / sha[:2] / sha, self.directory / token)
            self.index[key] = token
            atomic_json(self.index_path, self.index)
        return self._url(token)


def _render(record, message_id):
    def block(message):
        parts = []
        for part in message["parts"]:
            text = part.get("text")
            parts.append(text if isinstance(text, str) else f"[{part['type']}]")
        return [f"--- {message['role'].upper()} ---", *parts, ""]

    lines = [record["title"] or "Untitled original", str(record["created_at"] or "Date unknown"), ""]
    if message_id is not None:
        selected = [message for message in record["messages"] if message["message_id"] == message_id]
        if not selected:
            raise PKVError("NOT_FOUND", "The referenced message is missing from this original.")
        lines += ["===== THE MESSAGE THIS NOTE REFERS TO =====", "", *block(selected[0]), "===== FULL ORIGINAL =====", ""]
    for message in record["messages"]:
        lines += block(message)
    return "\n".join(lines).replace("\r\n", "\n")
