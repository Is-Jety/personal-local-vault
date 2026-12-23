"""The part of the archive that lives in the vault, in the folder 13-Archive.

It holds everything that came through Shared Intake: whole books under their own file names, and the cleaned text of
conversations and documents. Notes link to these files, the graph shows them, and AI tools may read them. An original from
Private Intake never comes here. Only the cleaned text that the owner approved does. It is listed apart, as approved.
"""
import re
import shutil
import unicodedata
from pathlib import PurePath

from .config import ensure_plain_path
from .errors import PKVError
from .ingest.storage import atomic_bytes, atomic_json, check_file, read_json, writer_lock
from .redact import redact

FOLDER = "13-Archive"
MARK = "vault:"  # Marks a link target as a path in the vault instead of a file link.
_BAD = re.compile(r'[<>:"/\\|?*#^\[\]%\x00-\x1f]+')
_FENCE = re.compile(r"^\s{0,3}(\x60{3,}|~{3,})")
_HEADER = re.compile(r"^===== (.+) =====$")
_CODE = re.compile(r"(\x60+)(?!\x60).*?(?<!\x60)\1(?!\x60)")
# A target is in angle brackets, or may hold one level of brackets, as in "Notes (old).txt".
_LOCAL_LINK = re.compile(r"\[([^\[\]\n]*)\]\((?!<?https?://)(?:<([^<>\n]*)>|((?:[^()\n]|\([^()\n]*\))*))\)")


def _no_address(title):
    """Take web addresses out of a title, unless nothing else is left."""
    short = re.sub(r"\[?\(?\bhttps?://[^\s()\[\]]*[)\]]*", " ", title)
    return " ".join(short.split()) or title


def _name(text, limit=110):
    name = " ".join(_BAD.sub(" ", unicodedata.normalize("NFC", text)).split())[:limit].strip(" .")
    return name or "Untitled"


def _unlink(line):
    """Turn links to local files into plain text, also when the label holds code. Links inside code stay as they are."""
    code = [match.span() for match in _CODE.finditer(line)]
    return _LOCAL_LINK.sub(lambda match: match[0] if any(start < match.start() and match.end() < end for start, end in code)
                           else f"{match[1]} ({match[2] or match[3] or ''})", line)


def _inert(line):
    """Stop a line of an old conversation from loading pictures, running HTML, or adding links and tags to the graph."""
    line = line.replace("![", "!\\[").replace("[[", "\\[\\[")
    line = re.sub(r"\]\(<(https?://[^<>\s]+)>\)", r"](\1)", line)
    line = _unlink(line)
    line = re.sub(r"<(?=[A-Za-z/!?])", "&lt;", line)
    line = re.sub(r"(?<![\w&/])#(?=\w)", r"\\#", line)
    return re.sub(r"^(\s*)(#{1,6}\s+)(.*)$", r"\1**\3**", line)


def readable(title, date, text):
    """Lay out cleaned text as a page Obsidian can show safely."""
    out, fence = [], None
    for line in text.splitlines():
        header = _HEADER.match(line)
        if header:
            if fence:
                out.append(fence)
            fence = None
            out.append("## " + header[1].capitalize())
            continue
        mark = _FENCE.match(line)
        if fence:
            out.append(line)
            if mark and mark[1].startswith(fence) and not line.strip().strip(fence[0]):
                fence = None
        elif mark:
            fence = mark[1]
            # Plain blocks only, because Obsidian and its plugins act on some block names.
            out.append(mark[1])
        else:
            line, pieces, last = _unlink(line), [], 0
            for code in _CODE.finditer(line):
                pieces += [_inert(line[last:code.start()]) if last < code.start() else "", code[0]]
                last = code.end()
            out.append("".join([*pieces, _inert(line[last:])]))
    if fence:
        out.append(fence)
    return f"# {_inert(title)}\n\n" + (f"Date: {date}\n\n" if date else "") + "\n".join(out) + "\n"


class VaultArchive:
    def __init__(self, config):
        self.vault = config.root / "vault"
        self.index_path = config.root / "operations" / "vault-archive.json"
        self.lock = config.root / "operations" / "journal" / "vault-archive.lock"
        self.shared_path = config.root / "operations" / "summaries" / "shared.json"
        self.library_path = config.root / "operations" / "books" / "library.json"

    def _load(self):
        ensure_plain_path(self.index_path)
        return read_json(self.index_path) if self.index_path.is_file() else {"sources": {}, "approved": {}, "files": {}}

    @staticmethod
    def _paths(index):
        return {path for group in index.values() for path in group.values()}

    def _path(self, relative):
        path = self.vault.joinpath(*relative.split("/"))
        if not relative.startswith(FOLDER + "/") or ".." in relative.split("/") or "\\" in relative or ":" in relative:
            raise PKVError("CONFLICT", "The index of the vault archive is damaged.")
        ensure_plain_path(path)
        return path

    def _target(self, row):
        return MARK + row if row and self._path(row).is_file() else None

    def source(self, identity):
        """The link target for a conversation or document, if it is in the vault archive."""
        return self._target(self._load()["sources"].get(identity))

    def file(self, sha):
        return self._target(self._load()["files"].get(sha))

    def owns(self, target):
        index = self._load()
        path = target.removeprefix(MARK)
        return target.startswith(MARK) and path in self._paths(index) and self._path(path).is_file()

    def codes(self):
        """The short code of every shared item and book, with its path in the vault and its source."""
        index, found = self._load(), {}
        for path, first in ((self.shared_path, lambda row: row["source_id"]), (self.library_path, lambda row: row["files"][0]["source_id"])):
            ensure_plain_path(path)
            for code, row in (read_json(path) if path.is_file() else {}).items():
                if row.get("removed"):
                    continue
                target = index["sources"].get(first(row))
                if target and self._path(target).is_file():
                    found[code] = {"path": target, "source": first(row)}
        return found

    def removed(self):
        """Sources of conversations the owner took out of the vault. They get no card and no copy again."""
        ensure_plain_path(self.shared_path)
        rows = read_json(self.shared_path).values() if self.shared_path.is_file() else ()
        return {row["source_id"] for row in rows if row.get("removed")}

    def drop(self, identity):
        """Delete the vault's copy of one conversation or document. The private archive keeps the original."""
        with writer_lock(self.lock):
            index = self._load()
            path = index["sources"].pop(identity, None)
            atomic_json(self.index_path, index)
            if path and path not in self._paths(index):
                self._path(path).unlink(missing_ok=True)

    def missing(self):
        return [path for path in self._paths(self._load()) if not self._path(path).is_file()]

    def count(self):
        paths = self._paths(self._load())
        return {folder.lower(): sum(path.startswith(f"{FOLDER}/{folder}/") for path in paths) for folder in ("Books", "Conversations", "Documents")}

    def _free(self, index, folder, stem, suffix):
        taken = {path.casefold() for path in self._paths(index)}
        number = 1
        while True:
            path = f"{FOLDER}/{folder}/{stem}{'' if number == 1 else f' {number}'}{suffix}"
            if path.casefold() not in taken and not self._path(path).exists():
                return path
            number += 1

    def put_text(self, identity, title, date, text, *, folder, approved=False):
        """Write the cleaned text of a conversation or document. A newer version replaces the file and keeps its name."""
        title = " ".join(redact(title)[0].split()) or "Untitled"
        full, title = title, _no_address(title)
        data = readable(title, date, redact(text)[0]).encode("utf-8")
        with writer_lock(self.lock):
            index = self._load()
            group = index["approved" if approved else "sources"]
            path = group.get(identity)
            old = path if path and title != full and path == f"{FOLDER}/{folder}/{_name(f'{date} {full}'.strip())}.md" else None
            if path is None or old:
                path = self._free(index, folder, _name(f"{date} {title}".strip()), ".md")
            target = self._path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.is_file() or target.read_bytes() != data:
                atomic_bytes(target, data)
            group[identity] = path
            atomic_json(self.index_path, index)
            if old and old not in self._paths(index):
                self._path(old).unlink(missing_ok=True)
        return MARK + path

    def put_file(self, sha, name, archive, *, folder, identity=None):
        """Copy an archived file into the vault under its own name, and check the copy."""
        size = (archive.blobs / sha[:2] / sha).stat().st_size
        with writer_lock(self.lock):
            index = self._load()
            path = index["files"].get(sha) or self._free(index, folder, _name(PurePath(name).stem), PurePath(name).suffix.lower())
            target = self._path(path)
            if not target.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                part = target.with_name(target.name + ".part")
                shutil.copyfile(archive.blobs / sha[:2] / sha, part)
                if not check_file(part, sha, size):
                    part.unlink()
                    raise PKVError("CONFLICT", "The copy for the vault does not match the archive.")
                part.replace(target)
            index["files"][sha] = path
            if identity:
                index["sources"][identity] = path
            atomic_json(self.index_path, index)
        return MARK + path

    def read(self, identity):
        """The text of one conversation or document. Files such as books are read with their own tools."""
        index = self._load()
        path = index["sources"].get(identity) or index["approved"].get(identity)
        if path is None or not path.endswith(".md") or not self._path(path).is_file():
            raise PKVError("NOT_FOUND", "No readable original of that note is in the vault archive.")
        return self._path(path).read_text(encoding="utf-8")
