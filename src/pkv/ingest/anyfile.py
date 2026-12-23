"""Archive any single file. Text is kept as text. Anything else is described by name, type and size.

An AI or the owner then looks at a file without text and writes its description.
"""
import hashlib
import re
import zipfile
from html import unescape
from pathlib import PurePosixPath

KIND = "any-file-v1"
PROVIDER = "file"
MAX_TEXT = 4 * 1024**2


def _word_text(path):
    """Read the words of a .docx file without interpreting anything else in it."""
    with zipfile.ZipFile(path) as package:
        info = package.getinfo("word/document.xml")
        if info.file_size > MAX_TEXT * 4:
            return ""
        raw = package.read(info).decode("utf-8")
    raw = re.sub(r"<w:(?:br|cr)\b[^>]*/>|</w:p>", "\n", raw)
    raw = re.sub(r"<w:tab\b[^>]*/>|</w:tc>", "\t", raw)
    return unescape(re.sub(r"<[^>]+>", "", raw)).strip()


def _plain_text(path, size):
    if size > MAX_TEXT:
        return ""
    raw = path.read_bytes()
    if raw.startswith(b"%PDF"):
        return ""  # Its inner code can look like text. The PDF reader handles it.
    for encoding in ("utf-8-sig", *(("utf-16",) if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else ())):
        try:
            text = raw.decode(encoding)
        except UnicodeError:
            continue
        # A few control characters are normal in logs. A null byte means the file is not text.
        if "\x00" not in text:
            return text.strip()
    return ""


def _members(path):
    try:
        with zipfile.ZipFile(path) as package:
            names = package.namelist()
    except (OSError, ValueError, zipfile.BadZipFile):
        return ""
    return f"\nIt is a package with {len(names)} entries:\n" + "\n".join(f"- {name}" for name in names[:200])


def read_file(path, name, size):
    """Return one record for the file, with its text when it has any."""
    name = PurePosixPath(name.replace("\\", "/")).name
    suffix = PurePosixPath(name).suffix.lower()
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024**2):
            digest.update(chunk)
    text = ""
    try:
        text = _word_text(path) if suffix == ".docx" else _plain_text(path, size)
    except (KeyError, OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        pass
    has_text = bool(text)
    if not has_text:
        text = f"File without readable text: {name}\nType: {suffix.lstrip('.') or 'unknown'}\nSize: {size:,} bytes" + _members(path)
    identity = "file-" + digest.hexdigest()
    return {
        "id": identity, "title": PurePosixPath(name).stem, "collection_method": "text_file" if has_text else "file_to_look_at",
        "messages": [{"id": identity + "-text", "role": "document", "content": [{"type": "text", "text": text}]}],
    }
