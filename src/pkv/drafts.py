"""Cleaned summaries that wait for the owner before they enter the vault.

Each draft is a readable Markdown file with a short code in its name. The owner
can edit the file, and its first heading becomes the note's title.
"""
import re
import secrets

from .config import ensure_plain_path
from .encoding import utc_now
from .errors import PKVError
from .index.search import refresh
from .ingest.storage import atomic_bytes, atomic_json, read_json
from .vault.markdown import escaped, file_title
from .vault.service import Vault

CODE = re.compile(r"[0-9a-f]{6}")


def folder(config):
    path = config.root / "operations" / "review"
    ensure_plain_path(path)
    return path


def write(config, title, body, details):
    # A new version of the same original replaces a draft the owner has not approved yet.
    for path in folder(config).glob("*.json"):
        if read_json(path).get("source_id") == details["source_id"]:
            _remove(config, path.stem)
    code = secrets.token_hex(3)
    title = " ".join(title.split()) or "Untitled summary"
    name = f"{file_title(title)} ({code}).md"
    atomic_bytes(folder(config) / name, f"# {escaped(title)}\n\n{body.strip()}\n".encode("utf-8"))
    atomic_json(folder(config) / f"{code}.json", {"schema_version": 2, "file": name, "created_at": utc_now(), **details})
    return code


def _open(config, code):
    if not CODE.fullmatch(code):
        raise PKVError("INVALID_INPUT", "Supply the six-character code from the draft's file name.")
    info = folder(config) / f"{code}.json"
    # The owner may rename the file, so find it by its code.
    files = list(folder(config).glob(f"*({code}).md"))
    if not info.is_file() or len(files) != 1:
        raise PKVError("NOT_FOUND", "That draft is not waiting for review.")
    return files[0], read_json(info)


def _remove(config, code):
    for path in [*folder(config).glob(f"*({code}).md"), folder(config) / f"{code}.json"]:
        path.unlink(missing_ok=True)


def waiting(config):
    """Codes only, because titles can be private."""
    rows = []
    for path in sorted(folder(config).glob("*.json")):
        info = read_json(path)
        rows.append({
            "draft": path.stem, "removed": sum(info["removed"].values()), "needs_closer_review": bool(info["unmatched_model_findings"]),
        })
    return rows


def approve(config, codes, *, hidden=False):
    vault, added = Vault(config), []
    opened = [(code, *_open(config, code)) for code in dict.fromkeys(codes)]
    for code, path, info in opened:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except UnicodeError as exc:
            raise PKVError("INVALID_INPUT", "A reviewed draft must use UTF-8.") from exc
        first, _, body = text.lstrip().partition("\n")
        if not first.startswith("# ") or not body.strip():
            raise PKVError("INVALID_INPUT", "A draft must start with a \"# Title\" line and contain text.")
        if any(mark in body.casefold() for mark in ("<iframe", "<script", "<img", "<link", "![")):
            raise PKVError("FORBIDDEN", "Remove active or embedded media from the draft.")
        record = vault.archive.source(info["source_id"], info["revision_id"])
        account = record["account_alias"]
        original = vault.originals.ensure(record)
        # A summary of an earlier version of this original is updated in place.
        existing = next((
            note["properties"]["id"] for note in vault.read_registered()
            if note["properties"]["type"] == "summary" and note["properties"]["sources"] == [info["source_id"]]), None)
        title = re.sub(r"\\(.)", r"\1", first[2:])
        # The original stays in the private archive. The text the owner approved goes into the vault's own.
        cleaned = vault.originals.open.put_text(info["source_id"], title, info["conversation_date"] or "", body, folder="Documents", approved=True) if vault.originals.open.source(info["source_id"]) is None else None
        saved = vault.save_generated(
            "summary", title=title, body=body, sources=[info["source_id"]],
            origin=account if account in ("shared-intake", "private-intake") else "archive", identity=existing,
            originals=[("View original", original), *([("View cleaned copy", cleaned)] if cleaned else [])], hidden=hidden,
            extra={"conversation_date": info["conversation_date"]},
        )
        evidence = config.root / "operations" / "summaries"
        evidence.mkdir(parents=True, exist_ok=True)
        atomic_json(evidence / f"{saved['id']}.json", {
            "schema_version": 1, "source_id": info["source_id"], "revision_id": info["revision_id"], **info["evidence"]})
        _remove(config, code)
        added.append(saved["id"])
    refresh(vault)
    return {"added": added, "hidden_from_cloud": hidden}


def discard(config, codes):
    for code in dict.fromkeys(codes):
        _open(config, code)
        _remove(config, code)
    return {"discarded": len(set(codes)), "originals": "kept_in_archive"}
