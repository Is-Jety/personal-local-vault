import base64
import binascii
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from ..config import ensure_plain_path
from ..encoding import canonical, decode_json, digest
from ..errors import PKVError
from ..ingest.storage import writer_lock
from ..originals import agent_text
from ..vault.markdown import EMAIL, ID_PATTERN, SECRET, safe_display, to_ids
from ..vault.service import cloud_ids, visible

SCHEMA_VERSION = 2
_TOKENS = re.compile(r"[^\W_]+", re.UNICODE)
_PLAIN_LIMIT = 5000
_CHARS = 1800
_COLUMNS = (
    "id", "kind", "title", "aliases", "tags", "body", "status", "path",
    "revision_id", "message_id", "part_index", "start_offset", "role", "cloud",
)
_DDL = """
CREATE TABLE meta (value TEXT NOT NULL);
CREATE TABLE documents (
 rowid INTEGER PRIMARY KEY, id TEXT NOT NULL, kind TEXT NOT NULL,
 title TEXT NOT NULL, aliases TEXT NOT NULL, tags TEXT NOT NULL, body TEXT NOT NULL,
 status TEXT NOT NULL, path TEXT NOT NULL, revision_id TEXT, message_id TEXT,
 part_index INTEGER, start_offset INTEGER, role TEXT, cloud INTEGER NOT NULL
);
CREATE INDEX documents_id ON documents(id);
CREATE INDEX documents_title ON documents(title COLLATE NOCASE);
"""


def _masked(value):
    return SECRET.sub(lambda match: " " * len(match[0]), value)


def vault_rows(notes, cloud, identities):
    """Rows as models see them: no archive references, and links written as note IDs."""
    for note in notes:
        props = note["properties"]
        if not visible(note):
            continue
        yield (
            props["id"], props["type"], safe_display(props["title"]),
            "\n".join(safe_display(item) for item in props.get("aliases", [])),
            " ".join(safe_display(item) for item in props.get("tags", [])),
            EMAIL.sub("[email removed]", _masked(to_ids(agent_text(note["body"]), note["path"], identities))), props["status"], note["path"],
            props.get("source_revision"), None, None, None, None, int(props["id"] in cloud),
        )


def source_rows(archive, observations, provider, account, card_paths):
    for identity, observation in sorted(observations.items()):
        if observation["provider"] != provider or observation["account_alias"] != account:
            continue
        record = archive.source(identity, observation["revision_id"])
        title = safe_display(record["title"] or "Untitled conversation")
        for message in record["messages"]:
            for part_index, part in enumerate(message["parts"]):
                text = part.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                clean = _masked(text)
                start = 0
                while start < len(clean):
                    stop = min(len(clean), start + _CHARS)
                    end = clean.rfind("\n", start + _CHARS // 2, stop)
                    if stop < len(clean) and end != -1:
                        stop = end + 1
                    body = clean[start:stop]
                    if body.strip():
                        yield (
                            identity, "source", title, "", "", body, "archived", card_paths[identity],
                            record["revision_id"], message["message_id"], part_index, start, message["role"], 0,
                        )
                    start = stop


def _signature(rows):
    fingerprint = hashlib.sha256()
    count = 0
    for row in rows:
        fingerprint.update(canonical(row) + b"\n")
        count += 1
    return fingerprint.hexdigest(), count


def _file_signature(path):
    ensure_plain_path(path)
    if not path.exists():
        return None
    fingerprint = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            fingerprint.update(block)
    return fingerprint.hexdigest()


def _meta(vault):
    return {
        "catalog": _file_signature(vault.archive.catalog),
        "vault_state": _file_signature(vault.state_path),
    }


def _database(vault, scope):
    return vault.operations / ("source-search.sqlite" if scope == "source" else "search.sqlite")


@contextmanager
def _open(path):
    ensure_plain_path(path)
    if not path.is_file():
        raise PKVError("NOT_FOUND", "The selected local search index has not been built.")
    # Each cache is checkpointed before publication and replaced on rebuild.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=3)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        try:
            value = db.execute("SELECT value FROM meta").fetchone()
            settings = decode_json(value[0]) if value is not None else {}
            if settings.get("schema_version") != SCHEMA_VERSION:
                raise PKVError("STALE_INDEX", "The local search index needs to be rebuilt.")
            yield db, settings
        except (sqlite3.DatabaseError, ValueError, TypeError, AttributeError) as exc:
            raise PKVError("STALE_INDEX", "The local search index failed to open or verify. Rebuild it.") from exc


def _write_index(path, rows, settings):
    ensure_plain_path(path)
    stage = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pkv-search-", suffix=".sqlite", delete=False) as file:
            stage = Path(file.name)
        fingerprint = hashlib.sha256()
        count = 0
        with closing(sqlite3.connect(stage, timeout=3)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            db.executescript(_DDL)
            fts = True
            try:
                db.execute("CREATE VIRTUAL TABLE documents_fts USING fts5(title,aliases,tags,body,tokenize='unicode61')")
            except sqlite3.OperationalError as exc:
                if "no such module: fts5" not in str(exc).lower():
                    raise
                fts = False
            columns = ",".join(_COLUMNS)
            marks = ",".join("?" for _ in _COLUMNS)
            with db:
                for row in rows:
                    cursor = db.execute(f"INSERT INTO documents({columns}) VALUES({marks})", row)
                    if fts:
                        db.execute(
                            "INSERT INTO documents_fts(rowid,title,aliases,tags,body) VALUES(?,?,?,?,?)",
                            (cursor.lastrowid, *row[2:6]),
                        )
                    fingerprint.update(canonical(row) + b"\n")
                    count += 1
                settings.update(
                    schema_version=SCHEMA_VERSION, backend="fts5" if fts else "bounded-scan",
                    row_count=count, index_revision=fingerprint.hexdigest(),
                )
                db.execute("INSERT INTO meta(value) VALUES(?)", (canonical(settings).decode("utf-8"),))
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        os.replace(stage, path)
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm"):
                Path(str(stage) + suffix).unlink(missing_ok=True)
    return settings


def build(vault, source_provider=None, source_account=None):
    if (source_provider is None) != (source_account is None):
        raise PKVError("INVALID_INPUT", "Raw source indexing needs both a provider and an account alias.")
    with writer_lock(vault.lock):
        notes, observations, stats = vault.build_locked()
        settings = _meta(vault)
        ordered = sorted(notes, key=lambda note: note["path"])
        general = _write_index(_database(vault, "vault"), vault_rows(ordered, cloud_ids(ordered), _identities(ordered)), {**settings, "scope": "vault"})
        source = None
        if source_provider is not None:
            cards = {note["properties"]["id"]: note["path"] for note in notes if note["properties"]["type"] == "source"}
            source = _write_index(
                _database(vault, "source"), source_rows(vault.archive, observations, source_provider, source_account, cards),
                {**settings, "scope": "source", "provider": source_provider, "account_alias": source_account},
            )
        ensure_plain_path(vault.operations / "vault-search-dirty.json")
        (vault.operations / "vault-search-dirty.json").unlink(missing_ok=True)
        return {**stats, "vault": general, "owner_source": source}


def refresh(vault):
    """Rebuild after an approved change, keeping the owner's conversation index if one exists."""
    provider = account = None
    path = _database(vault, "source")
    ensure_plain_path(path)
    if path.is_file():
        try:
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                settings = decode_json(db.execute("SELECT value FROM meta").fetchone()[0])
            provider, account = settings["provider"], settings["account_alias"]
        except (sqlite3.DatabaseError, ValueError, TypeError, KeyError) as exc:
            raise PKVError("STALE_INDEX", "The conversation search index cannot be read. Rebuild it.") from exc
    return build(vault, provider, account)


def _cursor(values):
    return base64.urlsafe_b64encode(canonical(values)).decode("ascii").rstrip("=")


def _offset(cursor, binding, max_offset=10000):
    if cursor is None:
        return 0
    try:
        if len(cursor) > 256:
            raise ValueError
        raw = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        key, value = decode_json(raw)
        if key != binding or type(value) is not int or not 0 <= value <= max_offset:
            raise ValueError
        return value
    except (ValueError, TypeError, binascii.Error, RecursionError) as exc:
        raise PKVError("INVALID_INPUT", "This cursor does not match the current search or index.") from exc


def _check_fresh(vault, settings):
    state = _meta(vault)
    dirty = vault.operations / "vault-search-dirty.json"
    ensure_plain_path(dirty)
    if dirty.exists() or any(settings.get(key) != value for key, value in state.items()):
        raise PKVError("STALE_INDEX", "The vault or archive has changed. Rebuild the selected search index.")


def _exact(row, query):
    folded = query.casefold()
    return folded in (row["id"].casefold(), row["title"].casefold(), *row["aliases"].casefold().splitlines())


def _plain_search(db, query, tokens, kind, offset, limit, cloud=False):
    if ID_PATTERN.fullmatch(query):
        return db.execute(
            "SELECT * FROM documents WHERE id=? AND (? IS NULL OR kind=?) AND cloud>=? ORDER BY rowid LIMIT ? OFFSET ?",
            (query, kind, kind, cloud, limit + 1, offset),
        ).fetchall(), False
    candidates = db.execute(
        "SELECT * FROM documents WHERE (? IS NULL OR kind=?) AND cloud>=? ORDER BY rowid LIMIT ?",
        (kind, kind, cloud, _PLAIN_LIMIT + 1),
    ).fetchall()
    matches = []
    for row in candidates[:_PLAIN_LIMIT]:
        joined = " ".join(row[name].casefold() for name in ("title", "aliases", "tags", "body"))
        exact = _exact(row, query)
        if exact or all(token.casefold() in joined for token in tokens):
            frequency = sum(joined.count(token.casefold()) for token in tokens)
            matches.append((not exact, -frequency, row["rowid"], row))
    matches.sort(key=lambda item: item[:3])
    return [row[-1] for row in matches[offset:offset + limit + 1]], len(candidates) > _PLAIN_LIMIT


def _fts_search(db, query, tokens, kind, offset, limit, cloud=False):
    phrase = " AND ".join('"' + token.replace('"', '""') + '"' for token in tokens)
    if ID_PATTERN.fullmatch(query):
        return db.execute(
            "SELECT * FROM documents WHERE id=? AND (? IS NULL OR kind=?) AND cloud>=? ORDER BY rowid LIMIT ? OFFSET ?",
            (query, kind, kind, cloud, limit + 1, offset),
        ).fetchall()
    return db.execute(
        """
        SELECT documents.*, bm25(documents_fts, 8, 6, 3, 1) AS rank
        FROM documents_fts JOIN documents ON documents_fts.rowid=documents.rowid
        WHERE documents_fts MATCH ? AND (? IS NULL OR documents.kind=?) AND documents.cloud>=?
        ORDER BY CASE WHEN documents.title=? COLLATE NOCASE OR
            instr(char(10)||lower(documents.aliases)||char(10),char(10)||lower(?)||char(10))>0
            THEN 0 ELSE 1 END, rank, documents.rowid
        LIMIT ? OFFSET ?
        """,
        (phrase, kind, kind, cloud, query, query, limit + 1, offset),
    ).fetchall()


def _snippet(text, tokens):
    if not text:
        return ""
    # Search the original text for a position so Unicode case expansion never
    # shifts the returned substring.
    matches = [match.start() for word in tokens if (match := re.search(re.escape(word), text, re.I))]
    begin = max(0, min(matches, default=0) - 55)
    end = min(len(text), begin + 194)
    middle = " ".join(text[begin:end].split())
    return ("…" if begin else "") + middle + ("…" if end < len(text) else "")


def _identities(notes):
    return {note["path"]: note["properties"]["id"] for note in notes}


def _currently_visible(vault, row):
    try:
        note = vault.current_note(row["path"])
        registry = vault._registry()
        # Hiding a source also hides what was written from it, even before the next rebuild.
        group, queue = {}, [note]
        while queue:
            item = queue.pop()
            props = item["properties"]
            group[props["id"]] = item
            queue += [
                vault.current_note(registry[key]["path"]) for key in props.get("sources", [])
                if key not in group and registry[key]["type"] != "source"
            ]
        paths = {record["path"]: key for key, record in registry.items()}
        current = next(vault_rows([note], cloud_ids(group.values()), paths), None)
        return current == tuple(row[key] for key in _COLUMNS)
    except (PKVError, OSError, KeyError, TypeError):
        return False


def search(vault, *, query, kind, scope, limit, cursor, explain, verify_live=False, cloud=False):
    query = query.strip()
    tokens = _TOKENS.findall(query)
    if not 1 <= limit <= 50 or len(query) > 300 or not 1 <= len(tokens) <= 24:
        raise PKVError("INVALID_INPUT", "Search needs 1–24 literal terms and a limit of 1–50.")
    with _open(_database(vault, scope)) as (db, settings):
        _check_fresh(vault, settings)
        binding = digest([settings["index_revision"], scope, kind, query, limit, cloud])
        offset = _offset(cursor, binding)
        bounded = False
        if settings["backend"] == "fts5":
            rows = _fts_search(db, query, tokens, kind, offset, limit, cloud)
        else:
            rows, bounded = _plain_search(db, query, tokens, kind, offset, limit, cloud)
        excluded = False
        if verify_live:
            verified = [row for row in rows if _currently_visible(vault, row)]
            excluded = len(verified) != len(rows)
            rows = verified
        results = []
        for row in rows[:limit]:
            output = {key: row[key] for key in ("id", "kind", "title", "status", "path", "revision_id")}
            output["snippet"] = _snippet(row["body"], tokens)
            if scope == "source":
                output.update({key: row[key] for key in ("message_id", "part_index", "start_offset", "role")})
            results.append(output)
        more = not excluded and len(rows) > limit and offset + limit <= 10000
        data = {"results": results, "scope": scope, "backend": settings["backend"]}
        if explain:
            data["ordering"] = "exact title or alias, weighted BM25, stable row order" if settings["backend"] == "fts5" else (
                "exact ID, title or alias, term frequency, stable row order"
            )
        warnings = ["FTS5 unavailable; search used a bounded text scan."] if settings["backend"] != "fts5" else []
        if bounded:
            warnings.append("The fallback scan stopped at its document limit.")
        if len(rows) > limit and not more:
            warnings.append("The search reached its pagination limit.")
        return data, warnings, _cursor([binding, offset + limit]) if more else None, settings["index_revision"]


def get_note(vault, identity, limit, cursor, *, verify_live=False, cloud=False):
    if not ID_PATTERN.fullmatch(identity) or not 1 <= limit <= 8000:
        raise PKVError("INVALID_INPUT", "Supply a valid note ID and a character limit from 1 to 8000.")
    with _open(_database(vault, "vault")) as (db, settings):
        _check_fresh(vault, settings)
        row = db.execute("SELECT * FROM documents WHERE id=? AND cloud>=?", (identity, cloud)).fetchone()
        if row is None or (verify_live and not _currently_visible(vault, row)):
            raise PKVError("NOT_FOUND", "No approved, accessible note has that ID.")
        binding = digest([settings["index_revision"], "get", identity, limit, cloud])
        offset = _offset(cursor, binding, max_offset=len(row["body"]))
        block = row["body"][offset:offset + limit].encode("utf-8")[:limit].decode("utf-8", errors="ignore")
        if not block and offset < len(row["body"]):
            raise PKVError("BUDGET_EXCEEDED", "The budget is too small for the next Unicode character.")
        end = offset + len(block)
        return {
            "id": identity, "path": row["path"], "title": row["title"], "status": row["status"],
            "body": block, "revision_id": row["revision_id"],
        }, _cursor([binding, end]) if end < len(row["body"]) else None, settings["index_revision"]


def index_status(vault):
    with _open(_database(vault, "vault")) as (_, settings):
        _check_fresh(vault, settings)
        return {"backend": settings["backend"], "index_revision": settings["index_revision"]}


def verify_index(vault, scope):
    with _open(_database(vault, scope)) as (db, settings):
        _check_fresh(vault, settings)
        notes = vault.read_registered()
        if scope == "vault":
            ordered = sorted(notes, key=lambda note: note["path"])
            original = vault_rows(ordered, cloud_ids(ordered), _identities(ordered))
        else:
            paths = {note["properties"]["id"]: note["path"] for note in notes if note["properties"]["type"] == "source"}
            original = source_rows(vault.archive, vault.archive.latest_sources(), settings["provider"],
                                   settings["account_alias"], paths)
        cols = ",".join(_COLUMNS)
        stored = _signature(tuple(row) for row in db.execute(f"SELECT {cols} FROM documents ORDER BY rowid"))
        expected = _signature(original)
        fts_ok = True
        if settings["backend"] == "fts5":
            fts_count = db.execute("SELECT count(*) FROM documents_fts").fetchone()[0]
            mismatched = db.execute(
                "SELECT rowid,title,aliases,tags,body FROM documents "
                "EXCEPT SELECT rowid,title,aliases,tags,body FROM documents_fts LIMIT 1"
            ).fetchone()
            fts_ok = fts_count == stored[1] and mismatched is None
        return {
            "equivalent": stored == expected == (settings["index_revision"], settings["row_count"]) and fts_ok,
            "scope": scope, "rows": stored[1], "backend": settings["backend"], "index_revision": stored[0],
        }
