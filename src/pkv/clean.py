"""Clean a file from Private Intake with a local model, and share it once the owner has checked it.

The model only names the private details. This code takes them out, so the rest of the text cannot change. The cleaned
page waits in Private Intake/To check with an approval number that no tool returns. The owner gives the model that number.
Only then is the original archived and removed, and the cleaned text put in Shared Intake.
"""
import hashlib
import re
import secrets
from pathlib import PurePath

from .books.pages import read_pdf
from .config import ensure_plain_path
from .encoding import utc_now
from .errors import PKVError
from .index.search import refresh
from .ingest import anyfile
from .ingest.probe import DOCUMENTS
from .ingest.storage import atomic_bytes, atomic_json, read_json
from .intake import _files, _remove_archived
from .layout import INTAKE
from .redact import redact
from .vault.markdown import file_title
from .vault.service import Vault

TO_CHECK = "To check"
REMOVED = "[private detail removed]"
PAGE = 6000
MAX_TEXT = 1024**2
_LINE = "===== CLEANED TEXT STARTS BELOW THIS LINE ====="
_LEFT = "Possible leftovers, please check: "
# Words that are often part of a name or address but give nobody away on their own.
_COMMON = set("""the and for from with doctor road street lane avenue drive crescent court close square park apartment suite unit floor
clinic hospital school college university church bank company group tools services limited ltd inc llc corp north south east west port new
january february march april may june july august september october november december""".split())
_READABLE = DOCUMENTS | {".markdown", ".csv", ".log", ".rtf", ".docx", ".pdf"}


def _folder(config):
    path = config.root / "intake" / INTAKE["private"] / TO_CHECK
    ensure_plain_path(path)
    return path


def _state_path(config, code):
    path = config.root / "operations" / "cleaning" / f"{code}.json"
    ensure_plain_path(path)
    return path


def _code(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()[:6]


def _find(config, code):
    for path in _files(config, "private"):
        if _code(path) == code:
            return path
    raise PKVError("NOT_FOUND", "No file in Private Intake has that code. Call list_private_files.")


def _page(config, code):
    pages = list(_folder(config).glob(f"*({code}).md")) if _folder(config).is_dir() else []
    return pages[0] if len(pages) == 1 else None


def _text(path):
    suffix, size = path.suffix.lower(), path.stat().st_size
    if suffix not in _READABLE:
        raise PKVError("UNSUPPORTED_FORMAT", "Only text, Markdown, web page, Word and PDF files can be cleaned here.")
    try:
        if suffix == ".docx":
            text = anyfile._word_text(path)
        elif suffix == ".pdf":
            text = "\n\n".join(page.strip() for page in read_pdf(path)["pages"] if page.strip())
        else:
            text = anyfile._plain_text(path, size)
    except PKVError:
        raise
    except Exception as exc:
        raise PKVError("UNSUPPORTED_FORMAT", "This file could not be read.") from exc
    if not text.strip():
        raise PKVError("UNSUPPORTED_FORMAT", "This file has no readable text.")
    if len(text) > MAX_TEXT:
        raise PKVError("BUDGET_EXCEEDED", "This file is over the 1 MB limit.")
    return text.replace("\r\n", "\n")


def _body(page):
    try:
        text = page.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    except UnicodeError as exc:
        raise PKVError("INVALID_INPUT", "The page to check must be saved as UTF-8 text.") from exc
    _, mark, body = text.partition(_LINE)
    if not mark or not body.strip():
        raise PKVError("INVALID_INPUT", "The page to check has lost its marker line. Delete it and clean the file again.")
    return body.strip()


def files(config):
    rows = []
    for path in _files(config, "private"):
        code = _code(path)
        rows.append({
            "code": code, "name": redact(path.name)[0], "can_be_cleaned": path.suffix.lower() in _READABLE,
            "state": "waiting for the owner's check" if _page(config, code) else "not cleaned yet",
        })
    return {"total": len(rows), "files": rows}


def read(config, code, start=0):
    """The text after the fixed rules, so that passwords and similar details never reach the chat."""
    page = _page(config, code)
    text = _body(page) if page else redact(_text(_find(config, code)))[0].strip()
    end = min(len(text), start + PAGE)
    return {"code": code, "already_cleaned_once": page is not None, "text": text[start:end], "next_start": end if end < len(text) else None}


def _take_out(text, detail):
    words = [re.escape(word) for word in detail.split()]
    # A detail matches as whole words, so that removing "Al" leaves "Also" alone.
    return re.subn(r"(?<!\w)" + r"\s+".join(words) + r"(?!\w)", REMOVED, text, flags=re.I)


def _leftovers(text, details, earlier):
    """Parts of a removed name that still stand alone in the text, such as a first name."""
    parts = {part for detail in details if len(detail.split()) > 1 for part in re.findall(r"[^\W\d_][\w'’-]+", detail)}
    parts = {part for part in parts if len(part) > 2 and part[0].isupper() and part.casefold() not in _COMMON} | set(earlier)
    # A word in small letters is an ordinary word, not the name.
    return sorted(part for part in parts if any(
        re.search(rf"(?<!\w){re.escape(form)}(?!\w)", text) for form in {part, part.capitalize(), part.upper()}))


def clean(config, code, details):
    """Take the named details out of every place they appear, and write the page the owner checks."""
    path, page = _find(config, code), _page(config, code)
    text, counts = redact(_body(page) if page else _text(path))
    title, _ = redact(path.stem)
    earlier = []
    if page:
        header = page.read_text(encoding="utf-8-sig").partition(_LINE)[0]
        earlier = [word for line in header.splitlines() if line.startswith(_LEFT) for word in line[len(_LEFT):].split(", ") if word]
        title = page.name[:-len(f" ({code}).md")]
    removed, missing = 0, []
    # Longer details go first, so that a full address is not broken up by its street name.
    for detail in sorted({" ".join(item.split()) for item in details}, key=len, reverse=True):
        if len(detail) < 2 or detail.casefold() in REMOVED.casefold():
            continue
        text, found = _take_out(text, detail)
        title, _ = _take_out(title, detail)
        removed += found
        if not found:
            missing.append(detail)
    left = _leftovers(text, details, earlier)
    number = f"{secrets.randbelow(9000) + 1000}"
    by_rule = sum(counts.values())
    before = read_json(_state_path(config, code)) if page and _state_path(config, code).is_file() else {}
    total = before.get("removed", 0) + removed + by_rule
    name = f"{file_title(title.replace(REMOVED, 'removed'))} ({code}).md"
    header = (
        f"CHECK THIS PAGE. Approval number: {number}\n\n"
        "Read the text below. You can edit it here and save. If something private is left, delete it yourself or tell the model.\n"
        "When it is good, give the model the approval number. Then the original goes to the private archive and the text below to Shared Intake.\n"
        "Any AI, including online ones, can read it after that.\n\n"
        f"Details removed so far: {total}\n" + (f"{_LEFT}{', '.join(left)}\n" if left else "") + f"\n{_LINE}\n\n")
    _folder(config).mkdir(parents=True, exist_ok=True)
    _state_path(config, code).parent.mkdir(parents=True, exist_ok=True)
    atomic_json(_state_path(config, code), {"schema_version": 1, "state": "to check", "approval": number, "wrong": 0, "removed": total})
    atomic_bytes(_folder(config) / name, (header + text.strip() + "\n").encode("utf-8"))
    if page and page.name != name:
        page.unlink()
    return {
        "code": code, "removed_now": removed, "removed_by_fixed_rules_now": by_rule, "not_found": missing, "possible_leftovers": left,
        "page_to_check": f"Private Intake/{TO_CHECK}/{name}",
        "next": ("The words in possible_leftovers were part of something you removed and are still in the text. Call clean_private_file again "
                 "with the ones that are private. Then ask the owner to check the page." if left else
                 "Ask the owner to open that page and check it. If it is good, they give you its approval number."),
    }


def finish(config, code, approval):
    """Archive the original, share the text the owner approved, and take both out of Private Intake."""
    path, page = _find(config, code), _page(config, code)
    if page is None or not _state_path(config, code).is_file():
        raise PKVError("CONFLICT", "Clean this file first. Then the owner has to check it.")
    state = read_json(_state_path(config, code))
    if state["wrong"] >= 3:
        raise PKVError("FORBIDDEN", "Too many wrong numbers. Clean the file again to get a new page and number.")
    if not secrets.compare_digest(str(approval).strip().encode(), state["approval"].encode()):
        atomic_json(_state_path(config, code), {**state, "wrong": state["wrong"] + 1})
        raise PKVError("FORBIDDEN", "That is not the approval number. Ask the owner for the number on the page. Never guess it.")
    text, late = redact(_body(page))
    vault = Vault(config)
    provider = "generic" if path.suffix.lower() in DOCUMENTS else anyfile.PROVIDER
    manifest, _ = vault.archive.add(path, provider, "private-intake")
    if manifest["parse_state"] not in ("parsed", "partial"):
        raise PKVError("UNSUPPORTED_FORMAT", "The archive could not read this file, so nothing was moved.")
    record, = [vault.archive.source(row["source_id"], row["revision_id"]) for row in manifest["records"] if "revision_id" in row]
    vault.originals.ensure(record)
    name = PurePath(page.name[:-len(f" ({code}).md")]).name
    shared = config.root / "intake" / INTAKE["shared"]
    target, number = shared / f"{name}.md", 1
    data = (text.strip() + "\n").encode("utf-8")
    while target.exists() and target.read_bytes() != data:
        number += 1
        target = shared / f"{name} {number}.md"
    ensure_plain_path(target)
    atomic_bytes(target, data)
    _remove_archived(path, manifest, vault.archive, keep_name=True)
    page.unlink()
    atomic_json(_state_path(config, code), {
        "schema_version": 1, "state": "shared", "shared_at": utc_now(), "source_id": record["source_id"], "revision_id": record["revision_id"],
        "shared_sha256": hashlib.sha256(data).hexdigest(), "removed": state["removed"] + sum(late.values())})
    refresh(vault)
    return {
        "code": code, "shared_as": f"Shared Intake/{target.name}", "original": "moved to the private archive",
        "next": "An AI connected to the vault with its writing tools can now sort Shared Intake and file it.",
    }


