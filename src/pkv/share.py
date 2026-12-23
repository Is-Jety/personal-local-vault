"""Cleaned copies of conversations the owner lets any AI read and file into the vault.

Copies have a short code and reach an AI through the vault's tools. The originals never
leave the archive, and the map from code to original stays out of the copies.
"""
import re
from datetime import datetime, timezone
from pathlib import PurePath

from .config import ensure_plain_path
from .errors import PKVError
from .index.search import refresh
from .organize import _notes, open_codes, plain
from .originals import can_open
from .ingest.storage import atomic_bytes, atomic_json, check_file, hash_stream, read_json, writer_lock
from .redact import redact
from .vault.markdown import LINK_PATTERN, file_title
from .vault.service import Vault, _relative_target, cloud_ids
from .vault_archive import MARK

PICTURES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
CODE = re.compile(r"c\d{3,}")
SPEAKERS = {"user": "OWNER", "assistant": "AI", "unknown": "DOCUMENT", "document": "DOCUMENT"}
# A path under the user folder would give away the account name on this computer.
_HOME = re.compile(r"(?:[A-Za-z]:|/[a-z])(?:\\+|/)Users(?:\\+|/)[^\\/\s\"'\x60]+", re.I)
_ACTIVE = re.compile(r"<(?:iframe|script|img|link|object|embed|style)\b|!\[|\bfile:|archive[/\\]originals", re.I)


_REMOVED = re.compile(r"\[[\w ]{2,20} removed\]")


def local_day(value):
    """The date on the owner's clock. Records store UTC, which is already tomorrow on an American evening."""
    if not value:
        return ""
    try:
        return datetime.fromisoformat(str(value)).astimezone().date().isoformat()
    except ValueError:
        return str(value)[:10]


def _folder(config):
    path = config.root / "operations" / "shared"
    ensure_plain_path(path)
    return path


def _map_path(config):
    path = config.root / "operations" / "summaries" / "shared.json"
    ensure_plain_path(path)
    return path


def _load(config):
    path = _map_path(config)
    return read_json(path) if path.is_file() else {}


def _text(record, told=None):
    """Write the conversation out. Messages copied from another shared chat are named, not repeated."""
    lines, last, told = [], None, {} if told is None else told
    copied = {}
    for message in record["messages"]:
        native = message["native_message_id"]
        if native in told:
            copied[told[native]] = copied.get(told[native], 0) + 1
            continue
        parts, tools = [], False
        for part in message["parts"]:
            if isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif part["type"] in ("unknown", "tool_data"):
                tools = True
            else:
                parts.append(f"[{part['type']}]")
        text = "\n\n".join(part for part in parts if part.strip())
        if tools:
            text = "[The AI used tools in this reply. Their output is not included.]\n\n" + text
        if text:
            when = local_day(message["created_at"])
            if copied:
                lines += [_repeats(copied), ""]
                copied, last = {}, None
            speaker = SPEAKERS.get(message["role"], message["role"].upper())
            header = f"===== {speaker}{' ' + when if when else ''} ====="
            lines += [text, ""] if header == last else [header, "", text, ""]
            last = header
    if copied:
        lines.append(_repeats(copied))
    return _HOME.sub("~", "\n".join(lines))


def _repeats(copied):
    return "\n".join(f"[{count} messages here repeat conversation {code}.]" for code, count in copied.items())


def file_time(path):
    """When a dropped file was last changed. It is the best date a plain document has."""
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()


def share(config, provider, account):
    """Share every archived conversation of one account. Existing copies are refreshed."""
    vault = Vault(config)
    records = [
        vault.archive.source(identity, row["revision_id"]) for identity, row in vault.archive.latest_sources().items()
        if row["provider"] == provider and row["account_alias"] == account
    ]
    return add(vault, [{"record": record} for record in records])


def add(vault, items):
    """Write one cleaned copy for each record and remember which original it came from."""
    config = vault.config
    folder, removed, empty, told, whole = _folder(config), {}, 0, {}, []
    folder.mkdir(parents=True, exist_ok=True)
    with writer_lock(config.root / "operations" / "journal" / "shared.lock"):
        shared = _load(config)
        codes = {row["source_id"]: code for code, row in shared.items()}
        for item in sorted(items, key=lambda item: (
            str(item["record"]["created_at"] or ""), str(item["record"]["updated_at"] or ""), item["record"]["source_id"],
        )):
            record = item["record"]
            if shared.get(codes.get(record["source_id"]), {}).get("removed"):
                continue  # The owner took it out, and a newer export must not bring it back.
            title = " ".join(redact(item.get("title") or record["title"] or "Untitled")[0].split())
            text, found = redact(item.get("text") or _text(record, told))
            # Every shared chat needs something from the owner. Documents and files have no speakers.
            spoken = any(message["role"] == "user" for message in record["messages"])
            if not text.strip() or not (spoken or record["provider"] in ("generic", "file")):
                empty += 1
                continue
            for kind, count in found.items():
                removed[kind] = removed.get(kind, 0) + count
            code = codes.get(record["source_id"]) or f"c{len(shared) + 1:03}"
            codes[record["source_id"]] = code
            for message in record["messages"]:
                if message["native_message_id"]:
                    told.setdefault(message["native_message_id"], code)
            old = shared.get(code, {})
            date = item.get("date") or old.get("date") or ""
            if record["updated_at"] or record["created_at"]:
                date = local_day(record["updated_at"] or record["created_at"])
            if old:
                (folder / old["file"]).unlink(missing_ok=True)
            name = f"{code} {date} {file_title(title)}.md".replace("  ", " ")
            shared[code] = {
                **({"skipped": old["skipped"]} if "skipped" in old and old["revision_id"] == record["revision_id"] else {}),
                **({"look_at": item["look_at"]} if item.get("look_at") else {}),
                "source_id": record["source_id"], "revision_id": record["revision_id"], "title": title, "date": date, "file": name,
            }
            atomic_bytes(folder / name, f"# {title}\n\nDate: {date}\n\n{text}".encode("utf-8"))
            if not item.get("look_at"):
                whole.append((record, title, date, item.get("text")))
        _map_path(config).parent.mkdir(parents=True, exist_ok=True)
        atomic_json(_map_path(config), shared)
    for record, title, date, text in whole:
        publish(vault, record, title, date, text)
    return {"shared": len(items) - empty, "without_text": empty, "sensitive_details_removed": removed}


def publish(vault, record, title, date, text=None):
    """Keep the whole cleaned conversation or document in the vault's archive folder."""
    folder = "Documents" if record["provider"] in ("generic", "file") else "Conversations"
    return vault.originals.open.put_text(record["source_id"], title, date, text or _text(record), folder=folder)


def publish_all(config):
    """Bring the vault's archive folder up to date with everything shared so far, and link the notes to it."""
    from .books import library

    vault, targets = Vault(config), {}
    if not vault.archive.verify()["intact"]:
        raise PKVError("CONFLICT", "The archive needs repair before files can be copied into the vault.")
    originals = vault.originals
    moved, before = {}, {row["source_id"]: originals.open.source(row["source_id"]) for row in _load(config).values()}

    def replace(old, new):
        if old and new and old != new:
            targets[old] = new

    for code in library._load(config):
        library.publish(vault, code)
        for part in library._book(config, code)["files"]:
            replace(originals.private_file_link(part["sha256"]), originals.open.file(part["sha256"]))
    waiting = 0
    for row in _load(config).values():
        if row.get("removed"):
            continue
        if row.get("look_at") and row["source_id"] not in _summaries(vault):
            waiting += 1
            continue
        record = vault.archive.source(row["source_id"], row["revision_id"])
        blob = _blob(vault, record, row)
        if blob is None:
            publish(vault, record, row["title"], row["date"])
        elif PurePath(blob[1]).suffix.lower() == ".pdf" or not _publish_file(vault, record, blob):
            continue  # A PDF is handled when its summary is saved, where its cleaned text is at hand.
        for old in originals.private_links(record):
            replace(old, originals.open.source(row["source_id"]))
    for identity, old in before.items():
        new = originals.open.source(identity)
        if old and new and old != new:
            moved[old.removeprefix(MARK)] = new.removeprefix(MARK)
    changed = vault.link_originals(targets, moved)
    refresh(vault)
    return {**originals.open.count(), "waiting_for_a_description": waiting, "notes_linked": changed}


def _publish_file(vault, record, blob):
    """Keep a described picture or other file. A kind that does not open in a viewer stays in the private archive."""
    if not can_open(blob[1]):
        return False
    vault.originals.open.put_file(blob[0].name, PurePath(blob[1]).name, vault.archive, folder="Documents", identity=record["source_id"])
    return True


def _original_links(vault, record, row):
    """Put a described file into the vault's archive folder and return the links for its summary."""
    blob, originals = _blob(vault, record, row), vault.originals
    text = originals.open.source(record["source_id"]) if blob else None
    if blob is None or (text is None or not text.endswith(".md")):
        if blob:
            _publish_file(vault, record, blob)
        return [("View original", originals.ensure(record, file=blob))]
    # This is a PDF with text. If something was removed from the text, the file itself stays in the private archive.
    if _REMOVED.search(_find(vault.config, _code(vault.config, record["source_id"]))[1].read_text(encoding="utf-8")):
        whole = originals.ensure(record, file=blob, private=True)
    else:
        whole = originals.open.put_file(blob[0].name, PurePath(blob[1]).name, vault.archive, folder="Documents")
    return [("View original", whole), ("View text", text)]


def _code(config, source):
    return next(code for code, row in _load(config).items() if row["source_id"] == source)


def list_originals(vault, cloud, unlinked=True):
    """List the whole books and conversations in the vault's archive folder, and the notes that link to each."""
    from .books import library

    notes, allowed = _notes(vault, cloud)
    codes = open_codes(vault, cloud, allowed)
    by_path = {row["path"]: code for code, row in codes.items()}
    linked, targets = {code: [] for code in codes}, set()
    for note in notes:
        if note["properties"]["type"] == "source":
            continue
        for target in set(LINK_PATTERN.findall(note["body"])):
            path = _relative_target(note["path"], target)
            targets.add(path)
            code = by_path.get(path)
            if code:
                linked[code].append(note["properties"]["id"])
    shared, books, seen, rows = _load(vault.config), library._load(vault.config), vault.archive.latest_sources(), []
    for code, row in codes.items():
        about = shared.get(code) or books[code]
        # A book can be several files, and each needs a link of its own.
        files = [vault.originals.open.file(part["sha256"]) for part in about["files"]] if code in books else []
        loose = sum(path is not None and path.removeprefix(MARK) not in targets for path in files)
        if unlinked and linked[code] and not loose:
            continue
        rows.append({
            "id": code, "title": about["title"], "date": about.get("date", ""), "came_from": "book" if code in books else seen[row["source"]]["provider"],
            "linked_from": [key for key in linked[code] if key in allowed], "skipped": about.get("skipped"),
            **({"files": len(files), "files_without_a_link": loose} if files else {}),
        })
    return {"total": len(rows), "originals": rows}


def read_original(vault, cloud, identity, start=0, limit=20_000):
    """Read the whole cleaned original behind a note or source."""
    notes = vault.read_registered()
    rows = {note["properties"]["id"]: note["properties"] for note in notes}
    codes = vault.originals.open.codes()
    if identity in codes:
        identity = codes[identity]["source"]
    source = identity
    if not identity.startswith("src_"):
        found = [key for key in rows.get(identity, {}).get("sources", []) if key.startswith("src_")]
        if len(found) != 1:
            raise PKVError("NOT_FOUND", "Give the ID of a summary or a source. Other notes list their summaries as sources.")
        source, = found
    if cloud:
        # A note the owner hides also hides the original it was made from.
        allowed = cloud_ids(notes)
        above = [key for key, props in rows.items() if props["type"] != "source" and source in props.get("sources", [])]
        if (identity != source and identity not in allowed) or any(key not in allowed for key in above):
            raise PKVError("NOT_FOUND", "No readable original of that note is in the vault archive.")
    text = vault.originals.open.read(source)
    stop = min(len(text), start + limit)
    return {"id": source, "text": text[start:stop], "next_start": stop if stop < len(text) else None}


def summarized_sources(vault):
    return set(_summaries(vault))


def _summaries(vault):
    return {
        note["properties"]["sources"][0]: note["properties"] for note in vault.read_registered()
        if note["properties"]["type"] == "summary" and len(note["properties"]["sources"]) == 1
    }


def conversations(vault, cloud=True, *, waiting_only=False, limit=None):
    """List shared copies and whether each already has a summary."""
    done, folder, rows = _summaries(vault), _folder(vault.config), []
    for code, row in sorted(_load(vault.config).items(), key=lambda item: int(item[0][1:])):
        path = folder / row["file"]
        if path.is_file() and not row.get("removed"):
            note = done.get(row["source_id"])
            hidden = note is not None and cloud and note.get("hidden_from_cloud")
            rows.append({
                "code": code, "title": row["title"], "date": row["date"], "characters": len(path.read_text(encoding="utf-8")),
                **({"look_at": "Shared Intake/" + row["look_at"]} if row.get("look_at") else {}),
                "summary_id": None if note is None or hidden else note["id"], "summarized": note is not None, "skipped": row.get("skipped"),
            })
    if waiting_only:
        rows = [row for row in rows if not row["summarized"] and not row["skipped"]]
    return {"total": len(rows), "conversations": rows[:limit]}


def _find(config, code):
    row = _load(config).get(code) if CODE.fullmatch(code) else None
    path = _folder(config) / row["file"] if row else None
    if path is None or not path.is_file():
        raise PKVError("NOT_FOUND", "That conversation is not shared.")
    return row, path


def read_conversation(vault, cloud, code, start=0, limit=20_000):
    text = _find(vault.config, code)[1].read_text(encoding="utf-8")
    stop = min(len(text), start + limit)
    return {"code": code, "text": text[start:stop], "next_start": stop if stop < len(text) else None}


def save_summary(vault, cloud, code, *, title, body):
    """Save the one summary of a shared conversation, or replace it and keep the old version."""
    row, _ = _find(vault.config, code)
    if not title.strip() or len(title) > 120 or not body.strip():
        raise PKVError("INVALID_INPUT", "A summary needs a short title and a body.")
    found = _ACTIVE.search(plain(body))
    if found:
        raise PKVError("FORBIDDEN", f"Use plain Markdown without HTML, embeds or archive links. Remove or reword: {found[0]}")
    if any(line.startswith("# ") or line.strip().casefold() in ("## sources", "## owner notes") for line in body.splitlines()):
        raise PKVError("INVALID_INPUT", "Leave out the title, Sources and Owner notes headings.")
    record = vault.archive.source(row["source_id"], row["revision_id"])
    existing = _summaries(vault).get(row["source_id"])
    if existing and cloud and existing.get("hidden_from_cloud"):
        raise PKVError("FORBIDDEN", "The owner hid this summary from cloud models.")
    links = _original_links(vault, record, row)
    saved = vault.save_generated(
        "summary", title=title, body=body, sources=[row["source_id"]], origin="archive",
        identity=existing["id"] if existing else None, originals=links,
        extra={"conversation_date": row["date"]}, writer="cloud AI" if cloud else "local AI",
    )
    refresh(vault)
    _clear_looked_at(vault, record, row)
    return {"id": saved["id"], "revision": saved["revision"], "characters": len(body)}


def _blob(vault, record, row):
    """The stored bytes of a file without text, so that View original opens the real file."""
    if record["collection_method"] != "file_to_look_at":
        return None
    sha = vault.archive.manifest(record["raw_locator"]["batch_id"])["blob_sha256"]
    return vault.archive.blobs / sha[:2] / sha, record["raw_locator"]["entry"]


def _clear_looked_at(vault, record, row):
    """Remove a described file from Shared Intake once the archive is known to hold the same bytes."""
    if not row.get("look_at"):
        return
    path = vault.config.root / "intake" / "Shared Intake" / row["look_at"]
    ensure_plain_path(path)
    if not path.is_file():
        return
    manifest = vault.archive.manifest(record["raw_locator"]["batch_id"])
    sha, size = manifest["blob_sha256"], manifest["byte_size"]
    with path.open("rb") as handle:
        same = hash_stream(handle, vault.config.limits.max_archive_bytes) == (sha, size)
    if same and check_file(vault.archive.blobs / sha[:2] / sha, sha, size):
        path.unlink()


def picture(vault, code):
    """Return the bytes and type of a shared picture, for an AI that can see."""
    row, _ = _find(vault.config, code)
    kind = PICTURES.get(row.get("look_at", "").rsplit(".", 1)[-1].lower())
    path = vault.config.root / "intake" / "Shared Intake" / row.get("look_at", "")
    ensure_plain_path(path)
    if kind is None or not path.is_file():
        raise PKVError("UNSUPPORTED_FORMAT", "This item is not a picture. Open the file named in look_at with your own tools.")
    if path.stat().st_size > 5 * 1024**2:
        raise PKVError("BUDGET_EXCEEDED", "This picture is over 5 MB. Open the file named in look_at with your own tools.")
    return path.read_bytes(), kind


def skip(vault, cloud, code, reason):
    """Record that a conversation holds nothing worth a note."""
    _find(vault.config, code)
    shared = _load(vault.config)
    if shared[code]["source_id"] in _summaries(vault):
        raise PKVError("CONFLICT", "This conversation already has a summary.")
    shared[code]["skipped"] = redact(" ".join(reason.split()))[0][:300]
    atomic_json(_map_path(vault.config), shared)
    _clear_looked_at(vault, vault.archive.source(shared[code]["source_id"], shared[code]["revision_id"]), shared[code])
    return {"code": code, "skipped": True}


def remove(config, code):
    """Take one conversation the owner has no use for out of the vault, and keep it out."""
    vault = Vault(config)
    row = _load(config).get(code) if CODE.fullmatch(code) else None
    if row is None or row.get("removed"):
        raise PKVError("NOT_FOUND", "That conversation is not in the vault.")
    if any(item["id"] == code and item["linked_from"] for item in list_originals(vault, False, False)["originals"]):
        raise PKVError("CONFLICT", "A note links to this conversation. Change that note first.")
    vault.remove_source(row["source_id"])
    with writer_lock(config.root / "operations" / "journal" / "shared.lock"):
        shared = _load(config)
        (_folder(config) / row["file"]).unlink(missing_ok=True)
        # The code stays taken, so that no other conversation ever gets it.
        shared[code] = {"source_id": row["source_id"], "revision_id": row["revision_id"], "title": "Removed", "date": "", "file": row["file"], "removed": True}
        atomic_json(_map_path(config), shared)
    vault.originals.open.drop(row["source_id"])
    refresh(vault)
    return {"removed": code, "original": "kept_in_private_archive"}


def finish(config):
    """Remove the shared copies after the owner accepts the result. Originals stay in the archive."""
    vault = Vault(config)
    if not vault.archive.verify()["intact"]:
        raise PKVError("CONFLICT", "The archive needs repair before shared copies can be removed.")
    removed = 0
    for row in conversations(vault)["conversations"]:
        _find(config, row["code"])[1].unlink()
        removed += 1
    return {"shared_copies_removed": removed, "originals": "kept_in_archive"}
