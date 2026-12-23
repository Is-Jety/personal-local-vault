"""Two intake folders, one archive.

Every file is copied into the archive and checked there before its intake copy is
removed. Shared Intake text becomes a vault note. Private Intake text becomes a
cleaned summary draft that waits for owner review.
"""
from . import private_files
from .config import ensure_plain_path
from .drafts import waiting
from .errors import PKVError
from .index.search import refresh
from .ingest.archive import Archive
from .ingest.probe import DOCUMENTS
from .ingest.storage import check_file, hash_stream
from .layout import INTAKE, INTAKE_RULES
from .vault.service import Vault

PREPARED = ".note.md"
EXPORTS = {".json", ".jsonl", ".zip"}
_MAX_TEXT = 1024**2


def _files(config, zone):
    folder = config.root / "intake" / INTAKE[zone]
    ensure_plain_path(folder)
    if not folder.is_dir():
        raise PKVError("NOT_FOUND", "Run init to create the intake folders.")
    return sorted(
        path for path in folder.iterdir()
        if path.is_file() and path.name != INTAKE_RULES and not path.name.startswith((".", "~$"))
        and path.name.lower() != "desktop.ini" and not (zone == "shared" and path.name.lower().endswith(PREPARED))
    )


def status(config):
    return {
        "shared_waiting": len(_files(config, "shared")), "private_waiting": len(_files(config, "private")),
        "drafts_waiting_for_review": waiting(config),
    }


def _remove_archived(path, manifest, archive, keep_name=False):
    """Delete an intake copy only when the archive holds the same intact bytes. A private file also gets a copy under its own name."""
    sha, size = manifest["blob_sha256"], manifest["byte_size"]
    with path.open("rb") as handle:
        current = hash_stream(handle, archive.config.limits.max_archive_bytes)
    if current != (sha, size) or not check_file(archive.blobs / sha[:2] / sha, sha, size):
        raise PKVError("CONFLICT", "The archive copy does not match, so the intake file was kept.")
    if keep_name:
        private_files.keep(archive.config, manifest, archive.blobs / sha[:2] / sha)
    path.unlink()


def process(config, zone, *, provider="generic", account=None, kind="research", title=None, body_file=None, model=None,
            path=None):
    waiting = _files(config, zone)
    if path is not None:
        path = path.absolute()
        if path not in waiting:
            raise PKVError("FORBIDDEN", "Choose a file directly inside the selected intake folder.")
        waiting = [path]
    if (title or body_file) and (zone != "shared" or len(waiting) != 1):
        raise PKVError("INVALID_INPUT", "A title or prepared note needs one selected Shared Intake file.")
    results = []
    for number, item in enumerate(waiting, 1):
        try:
            result = _process_one(
                config, zone, item, provider=provider, account=account, kind=kind, title=title, body_file=body_file, model=model,
            )
        except PKVError as exc:
            # Names can be sensitive, so report the position in the folder listing.
            result = {"state": "kept_in_intake", "code": exc.code, "reason": str(exc)}
        except OSError as exc:
            result = {"state": "kept_in_intake", "code": "INTERNAL", "reason": type(exc).__name__}
        results.append({"file": number, **result})
    return {
        "zone": zone, "results": results, "left_in_intake": sum(row["state"] == "kept_in_intake" for row in results),
    }


def _process_one(config, zone, path, *, provider, account, kind, title, body_file, model):
    suffix = path.suffix.lower()
    if suffix not in DOCUMENTS | EXPORTS:
        raise PKVError("UNSUPPORTED_FORMAT", "Use a text, Markdown, HTML, JSON or ZIP file.")
    is_document = suffix in DOCUMENTS
    own_alias = zone + "-intake"
    if account not in (None, own_alias) and (zone == "shared" or is_document):
        raise PKVError("INVALID_INPUT", "Only a conversation export in Private Intake can use another account alias.")
    if is_document:
        provider = "generic"
        if path.stat().st_size > _MAX_TEXT:
            raise PKVError("BUDGET_EXCEEDED", "This document is over the 1 MB intake limit.")
        if zone == "private":
            if model is None:
                raise PKVError("BACKEND_UNAVAILABLE", "Private Intake needs the local model for its second privacy check.")
            model.check_ready()
    prepared = None
    if body_file is not None:
        body_file = body_file.absolute()
        ensure_plain_path(body_file)
        if body_file.parent != path.parent or not body_file.name.lower().endswith(PREPARED) or not body_file.is_file():
            raise PKVError("FORBIDDEN", "Put the prepared note beside the original, with a name ending in .note.md.")
        try:
            prepared = body_file.read_text(encoding="utf-8")
        except UnicodeError as exc:
            raise PKVError("INVALID_INPUT", "The prepared note must use UTF-8.") from exc
    archive = Archive(config)
    manifest, _ = archive.add(path, provider, account or own_alias)
    if manifest["parse_state"] not in ("parsed", "partial"):
        raise PKVError("UNSUPPORTED_FORMAT", "The archive could not read this file's contents.")
    records = [
        archive.source(row["source_id"], row["revision_id"]) for row in manifest["records"] if "revision_id" in row
    ]
    vault = Vault(config)
    for record in records:
        vault.originals.ensure(record)
    if not is_document:
        refresh(vault)
        _remove_archived(path, manifest, archive, keep_name=zone == "private")
        return {"state": "archived", "conversations": len(records), "next": "Run summarize, then review the drafts."}

    record, = records
    text = "\n\n".join(
        part["text"] for message in record["messages"] for part in message["parts"] if isinstance(part.get("text"), str)
    )
    if zone == "private":
        from .summaries.write import Model, summarize

        result = summarize(vault, Model(config, model), record)
        refresh(vault)
        _remove_archived(path, manifest, archive, keep_name=True)
        return result

    vault.originals.open.put_text(record["source_id"], title or path.stem, "", text, folder="Documents")
    refresh(vault)
    note = _register(vault, record, prepared if prepared is not None else text, kind, title or path.stem, "shared-intake")
    _remove_archived(path, manifest, archive)
    if body_file is not None:
        body_file.unlink()  # The registered note now holds this text.
    return {"state": "added_to_vault", **note}


def _status(kind):
    return {"project": "unknown", "question": "open"}.get(kind, "accepted")


def _register(vault, record, body, kind, title, origin, sensitivity="private"):
    # An interrupted run must not add the same original twice.
    for note in vault.read_registered():
        props = note["properties"]
        if props.get("origin") == origin and props.get("sources") == [record["source_id"]]:
            refresh(vault)
            return {"id": props["id"], "already_added": True}
    result = vault.register(
        body, kind=kind, title=title, status=_status(kind), sensitivity=sensitivity, sources=[record["source_id"]],
        origin=origin, originals=[("View original", vault.originals.ensure(record))],
    )
    refresh(vault)
    return {"id": result["id"], "sensitive_details_removed": result["sensitive_details_removed"]}


def clear_inbox(config):
    """Remove old inbox files whose exact bytes are already in the archive."""
    archive = Archive(config)
    if not archive.verify()["intact"]:
        raise PKVError("CONFLICT", "The archive needs repair before originals can be moved.")
    archived = {}
    for batch in archive._batches():
        manifest = archive.manifest(batch)
        archived[manifest["blob_sha256"]] = manifest
    moved = kept = 0
    for path in sorted(archive.inbox.rglob("*")):
        ensure_plain_path(path)
        if not path.is_file():
            continue
        with path.open("rb") as handle:
            sha, _ = hash_stream(handle, config.limits.max_archive_bytes)
        if sha in archived:
            _remove_archived(path, archived[sha], archive)
            moved += 1
        else:
            kept += 1
    return {"moved_to_archive": moved, "kept_because_not_archived": kept}


def build_originals(config, source_ids=()):
    vault = Vault(config)
    observations = vault.archive.latest_sources()
    unknown = set(source_ids) - set(observations)
    if unknown:
        raise PKVError("NOT_FOUND", "A selected source is not in the archive.")
    for identity in source_ids or sorted(observations):
        vault.originals.ensure(vault.archive.source(identity, observations[identity]["revision_id"]))
    refresh(vault)
    return {"readable_originals": len(source_ids or observations)}
