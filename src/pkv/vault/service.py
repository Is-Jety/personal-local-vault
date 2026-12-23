import hashlib
import posixpath
import re
import unicodedata
import uuid
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from ..config import ensure_plain_path
from ..encoding import canonical, digest, utc_now
from ..errors import PKVError
from ..ingest.archive import Archive
from ..ingest.storage import atomic_bytes, atomic_json, read_json, writer_lock
from ..layout import VAULT_FILES
from ..originals import Originals, agent_text
from ..redact import redact
from ..vault_archive import FOLDER, MARK
from .markdown import ID_PATTERN, LINK_PATTERN, PREFIXES, escaped, file_title, link, note_text, parse_note, safe_display, slug, to_ids, to_paths

_REGISTRY = "99-System/Registry"
_OWNER_NOTES = "\n## Owner notes\n"
_PAGE_SIZE = 100
# Each page of these kinds has a folder of its own, which also holds its subpages.
_OWN_FOLDER = ("topic", "book")
_KINDS = {"Projects": "project", "Ideas": "idea", "Concepts": "concept", "Research": "research", "Decisions": "decision",
          "Requirements": "requirement", "Books": "book"}
_INERT_HEADER = "# Personal Knowledge Vault\n"
_INDEX_ROOT = "09-Indexes"
_SOURCE_INDEX = f"{_INDEX_ROOT}/Sources.md"
_MAX_NOTE_BYTES = 2 * 1024**2
_LOCAL_CORE_PLUGINS = {
    "file-explorer": True, "global-search": True, "switcher": True,
    "graph": True, "backlink": True, "outgoing-link": True, "tag-pane": True,
    "properties": True, "page-preview": True, "command-palette": True,
    "bookmarks": True, "outline": True, "sync": False, "publish": False,
}


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def registry_path(identity, kind):
    return f"{_REGISTRY}/{kind}/{identity.split('_', 1)[1][:2]}/{identity}.json"


def note_path(kind, title, identity):
    return f"{PREFIXES[kind][1]}/{slug(title)}--{identity.split('_', 1)[1]}.md"


def original_line(label, path, target):
    """The line of a note that opens its original."""
    return "- " + (link(label, path, target.removeprefix(MARK)) if target.startswith(MARK) else f"[{escaped(label)}]({target})")


def visible(note):
    """Whether a note takes part in search, indexes and AI tools. The owner's own unapproved notes do not."""
    props = note["properties"]
    if props["sensitivity"] == "restricted":
        return False
    # An AI's note says "proposed" about the idea itself. The note is finished.
    return "written_by" in props or props["status"] not in ("proposed", "draft")


def cloud_ids(notes):
    """Notes a cloud model may read: cleaned ones the owner has not hidden, and nothing built on a hidden note."""
    rows = {note["properties"]["id"]: note["properties"] for note in notes}
    hidden = {key for key, props in rows.items() if props.get("hidden_from_cloud") or props["sensitivity"] == "restricted"}
    while True:
        more = {key for key, props in rows.items() if key not in hidden and hidden.intersection(props.get("sources", []))}
        if not more:
            break
        hidden |= more
    # Source cards name uncleaned originals, so only Shared Intake ones are open.
    return {
        note["properties"]["id"] for note in notes if visible(note) and note["properties"]["id"] not in hidden
        and (note["properties"]["type"] != "source" or note["properties"].get("origin") == "shared-intake")
    }


def _properties(note):
    return note["properties"]


def _sort(note):
    props = _properties(note)
    date = props["updated_at"] or props["created_at"] or ""
    return str(date), props["id"]


def _registry_record(note, source=None):
    props = _properties(note)
    value = {
        "schema_version": 1, "id": props["id"], "path": note["path"], "type": props["type"],
        "aliases": props.get("aliases", []), "status": props["status"], "sensitivity": props["sensitivity"],
    }
    if source is not None:
        value.update(source_revision=source, version=props["revision"])
    return value


def _parse(raw, path):
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise PKVError("INVALID_INPUT", "Vault notes must use UTF-8.") from exc
    # Some editors save Windows line endings, which would hide the owner notes marker.
    props, body = parse_note(text.replace("\r\n", "\n"))
    return {"path": path, "properties": props, "body": body, "text_sha256": _hash(raw)}


def _relative_target(parent, target):
    if target.startswith("#"):
        return parent
    decoded = unquote(target.split("#", 1)[0])
    if not decoded or decoded.startswith("/") or "\\" in decoded or ":" in decoded:
        return None
    result = posixpath.normpath(posixpath.join(posixpath.dirname(parent), decoded))
    if result in (".", "..") or result.startswith("../"):
        return None
    return result


class Vault:
    def __init__(self, config, *, old_folders=False):
        self.config = config
        self.root = config.root / "vault"
        self.operations = config.root / "operations"
        self.archive = Archive(config)
        self.originals = Originals(config)
        self.lock = self.operations / "journal" / "vault.lock"
        self.plan_path = self.operations / "journal" / "vault-pending.json"
        self.state_path = self.operations / "vault-generated.json"
        ensure_plain_path(self.root)
        if not self.root.is_dir():
            raise PKVError("NOT_FOUND", "Initialize the private root before building the vault.")
        if not old_folders and (self.root / "00-System").exists():
            raise PKVError("CONFLICT", "This vault has the older folder numbers. Run: pkv vault renumber")

    def path(self, relative):
        parts = PurePosixPath(relative)
        if (
            parts.is_absolute() or ".." in parts.parts or not parts.parts
            or "\\" in relative or ":" in relative
        ):
            raise PKVError("FORBIDDEN", "Invalid vault-relative path.")
        path = self.root.joinpath(*parts.parts)
        ensure_plain_path(path)
        return path

    def _read(self, relative):
        path = self.path(relative)
        if not path.exists():
            return None
        if not path.is_file() or path.stat().st_size > _MAX_NOTE_BYTES:
            raise PKVError("BUDGET_EXCEEDED", "A vault document exceeds the supported file limit.")
        return path.read_bytes()

    def code_paths(self):
        """Whole books and conversations that a note can link to, by code."""
        return {code: row["path"] for code, row in self.originals.open.codes().items()}

    def _registry(self):
        directory = self.path(_REGISTRY)
        records = {}
        for candidate in sorted(directory.glob("*/*/*.json")):
            relative = candidate.relative_to(self.root).as_posix()
            record = read_json(self.path(relative))
            try:
                identity = record["id"]
                kind = record["type"]
                if (
                    record["schema_version"] != 1 or not ID_PATTERN.fullmatch(identity)
                    or kind not in PREFIXES or not identity.startswith(PREFIXES[kind][0] + "_")
                    or registry_path(identity, kind) != relative
                    or not record["path"].startswith(PREFIXES[kind][1] + "/")
                    or identity in records
                ):
                    raise ValueError
                self.path(record["path"])
            except (KeyError, TypeError, AttributeError, ValueError) as exc:
                raise PKVError("CONFLICT", "A vault registry record is invalid.") from exc
            records[identity] = record
        return records

    def manual_notes(self, registry):
        notes = []
        seen = set()
        for kind, (_, folder) in PREFIXES.items():
            if kind == "source":
                continue
            pattern = "**/*.md" if kind in _OWN_FOLDER else "*.md"
            for item in sorted(self.path(folder).glob(pattern)):
                path = item.relative_to(self.root).as_posix()
                note = _parse(self._read(path), path)
                props = _properties(note)
                identity = props["id"]
                if props["type"] != kind or identity in seen:
                    raise PKVError("CONFLICT", "Manual note type, location or stable ID conflicts.")
                if identity in registry and registry[identity]["path"] != path:
                    raise PKVError("CONFLICT", "A registered note's stable path changed.")
                seen.add(identity)
                notes.append(note)
        return notes

    def _managed_hash(self, data, path):
        if data is None:
            return None
        if path.startswith("10-Sources/"):
            data = data.split(_OWNER_NOTES.encode("utf-8"), 1)[0]
        return _hash(data)

    def _materialize(self, documents, registry_outputs):
        def load(path, fallback):
            ensure_plain_path(path)
            return read_json(path) if path.is_file() else fallback

        state = load(self.state_path, {})
        prior = load(self.plan_path, {})
        pending = {}
        writes = {}
        for path, data in {**documents, **registry_outputs}.items():
            existing = self._read(path)
            current = self._managed_hash(existing, path)
            next_hash = self._managed_hash(data, path)
            if current != next_hash and existing is not None and path in documents:
                baseline = VAULT_FILES.get(path)
                expected = state.get(path)
                recovery = prior.get(path)
                if current not in (expected, recovery, _hash(baseline.encode("utf-8")) if baseline else None):
                    raise PKVError("CONFLICT", "A generated vault page has owner edits outside the owner notes section.")
            pending[path] = next_hash
            if existing != data:
                writes[path] = existing, data
        if not writes and state == pending and not prior:
            return 0
        atomic_json(self.plan_path, pending)
        for path, (old, new) in writes.items():
            if self._read(path) != old:
                raise PKVError("CONFLICT", "A vault file changed during publication.")
            atomic_bytes(self.path(path), new)
        atomic_json(self.state_path, pending)
        self.plan_path.unlink(missing_ok=True)
        return len(writes)

    def _source_card(self, record, observation, previous):
        identity = record["source_id"]
        account = record["account_alias"]
        if account == "private-intake":
            # Private names stay out of titles, filenames and indexes.
            proposed = "Private original " + identity.split("_", 1)[1][:8]
        else:
            proposed = safe_display(redact(record["title"] or "Untitled conversation")[0])
        title = proposed or "Untitled conversation"
        path = previous["path"] if previous else note_path("source", title, identity)
        snapshot = record["revision_id"]
        version = 1 if not previous else previous["version"] + (previous["source_revision"] != snapshot)
        props = {
            "schema_version": 1, "id": identity, "type": "source", "title": title,
            "status": "archived", "sensitivity": "private",
            "created_at": record["created_at"], "updated_at": record["updated_at"],
            "revision": version, "provider": record["provider"], "account_alias": record["account_alias"],
            "source_revision": snapshot,
        }
        if account in ("shared-intake", "private-intake"):
            props["origin"] = account
        original = self.originals.link(identity, snapshot)
        existing = self._read(path)
        if existing is not None:
            _parse(existing, path)
        owner = existing.decode("utf-8").partition(_OWNER_NOTES)[2] if existing is not None else ""
        missing = sum(item["availability"] == "missing" for item in record["attachments"])
        unknown = sum(item["availability"] == "unknown" for item in record["attachments"])
        observed = len(record["messages"])
        coverage = [
            f"- {observed} {'message' if observed == 1 else 'messages'} supplied.",
            f"- Export completeness: {escaped(record['completeness'])}.",
        ]
        if missing or unknown:
            coverage.append(f"- Attachment originals: {missing} missing, {unknown} unverified.")
        if not record.get("topology_known"):
            coverage.append("- The export supplied message order without parent relationships.")
        body = "\n".join([
            f"# {escaped(title)}", "",
            f"[Source index]({posixpath.relpath(_SOURCE_INDEX, posixpath.dirname(path))})", "",
            f"- Provider: {escaped(record['provider'])}",
            f"- Account: {escaped(record['account_alias'])}",
            f"- Revision: \x60{snapshot}\x60",
            f"- Archive batch: \x60{observation['batch_id']}\x60",
            *([original_line("View original", path, original)] if original else []),
            "", "## Coverage", "", *coverage, "",
            "Use the local source command with the stable ID and revision to retrieve an authorized excerpt.",
            "",
        ]) + _OWNER_NOTES + owner
        raw = note_text(props, body).encode("utf-8")
        return raw, _parse(raw, path)

    @staticmethod
    def _pages(path, label, notes, *, sort=None, reverse=False):
        notes = sorted(notes, key=sort or (lambda note: (_properties(note)["title"].casefold(), note["path"])),
                       reverse=reverse)
        if not notes:
            return {path: f"# {label}\n\nNo entries yet.\n"}
        chunks = [notes[i:i + _PAGE_SIZE] for i in range(0, len(notes), _PAGE_SIZE)]
        paths = [path, *(path[:-3] + f"-{i}.md" for i in range(2, len(chunks) + 1))]
        result = {}
        for i, (output, chunk) in enumerate(zip(paths, chunks)):
            heading = [f"# {label}", ""]
            navigation = []
            if i > 0:
                navigation.append(link("Previous page", output, paths[i - 1]))
            if i + 1 < len(paths):
                navigation.append(link("Next page", output, paths[i + 1]))
            if navigation:
                heading += [" · ".join(navigation), ""]
            lines = []
            for note in chunk:
                props = _properties(note)
                reference = link(props["title"], output, note["path"])
                if props["type"] == "project":
                    description = safe_display(next(
                        (line for line in note["body"].splitlines() if line.strip() and not line.startswith("#")), ""
                    ))
                    date = props["updated_at"] or props["created_at"] or "date unknown"
                    extra = f" · {escaped(props['status'])} · {escaped(str(date))}"
                    if description:
                        extra += f" · {escaped(description)}"
                    lines.append(f"- {reference} · \x60{props['id']}\x60{extra}")
                else:
                    lines.append(f"- {reference}")
            result[output] = "\n".join([*heading, *lines, ""])
        return result

    def _navigation(self, notes):
        by_provider, by_month, by_tag = defaultdict(list), defaultdict(list), defaultdict(list)
        for note in notes:
            props = _properties(note)
            if props["type"] == "source":
                by_provider[props["provider"]].append(note)
            date = props["updated_at"] or props["created_at"]
            if date is not None:
                by_month[str(date)[:7]].append(note)
            for tag in set(props.get("tags", [])):
                by_tag[tag].append(note)
        indexes = {}
        sources = ["# Sources", "", "Conversation cards link to the local archive by stable ID and revision.", ""]
        for provider, selected in sorted(by_provider.items()):
            path = f"{_INDEX_ROOT}/Sources-{provider}.md"
            indexes.update(self._pages(path, f"{provider.title()} sources", selected))
            sources.append(f"- {link(provider.title(), _SOURCE_INDEX, path)} · {len(selected)}")
        counts = self.archive.status()
        if counts["batches"]:
            sources.extend(["", f"{counts['batches']} recorded archive batches. Conversation coverage applies to supplied archives."])
        if not by_provider:
            sources.append("No source cards yet.")
        indexes[_SOURCE_INDEX] = "\n".join([*sources, ""])
        for name, selected in {
            **{label: [note for note in notes if _properties(note)["type"] == kind] for label, kind in _KINDS.items()},
            "Unresolved": [note for note in notes if _properties(note)["type"] == "question" and _properties(note)["status"] == "open"],
            "Recent-Changes": notes,
        }.items():
            indexes.update(self._pages(f"{_INDEX_ROOT}/{name}.md", name.replace("-", " "), selected,
                                       sort=_sort if name == "Recent-Changes" else None,
                                       reverse=name == "Recent-Changes"))
        topic = f"{_INDEX_ROOT}/Topics.md"
        topics = ["# Topics", ""]
        for note in sorted(notes, key=lambda item: item["path"].casefold()):
            if _properties(note)["type"] == "topic":
                # Topics/Name/Name.md is a main page. Deeper pages are its subtopics.
                depth = note["path"].count("/") - 2
                topics.append("  " * depth + f"- {link(note['path'].rsplit('/', 1)[1][:-3], topic, note['path'])}")
        topics += ["", "## Tags", ""]
        for tag, selected in sorted(by_tag.items()):
            path = f"{_INDEX_ROOT}/Domains/{slug(tag)}-{digest(tag)[:12]}.md"
            topics.append(f"- {link(tag, topic, path)}")
            indexes.update(self._pages(path, escaped(tag), selected))
        if not by_tag:
            topics.append("No approved topic tags yet.")
        indexes[topic] = "\n".join([*topics, ""])
        timeline = f"{_INDEX_ROOT}/Timeline.md"
        months = ["# Timeline", ""]
        for month, selected in sorted(by_month.items(), reverse=True):
            if not re.fullmatch(r"\d{4}-\d{2}", month):
                continue
            path = f"{_INDEX_ROOT}/Timeline-{month}.md"
            months.append(f"- {link(month, timeline, path)}")
            indexes.update(self._pages(path, month, selected))
        indexes[timeline] = "\n".join([*months, ""])
        indexes[f"{_INDEX_ROOT}/Conflicts.md"] = "# Conflicts\n\nNo reviewed conflicts have been recorded.\n"
        indexes["INDEX.md"] = _INERT_HEADER + "\n" + "\n".join([
            f"- {link(label, 'INDEX.md', target)}" for label, target in (
                ("Topics", topic), *((label, f"{_INDEX_ROOT}/{label}.md") for label in _KINDS), ("Sources", _SOURCE_INDEX),
                ("Timeline", timeline), ("Recent changes", f"{_INDEX_ROOT}/Recent-Changes.md"),
                ("Open questions", f"{_INDEX_ROOT}/Unresolved.md"), ("Conflicts", f"{_INDEX_ROOT}/Conflicts.md"),
                ("Vault navigation", "99-System/Navigation.md"),
            )
        ]) + "\n"
        indexes["99-System/Navigation.md"] = (
            "# Navigation\n\nStart with [the vault index](../INDEX.md). Conversation cards contain archive references. "
            "Use ordinary Markdown links and the Backlinks pane to follow relationships. "
            "Keep manual drafts in 11-Inbox until you approve them for addition.\n\n"
            "Use \x60pkv search \"words\"\x60 for approved vault notes. "
            "The owner can use \x60pkv search \"words\" --scope source\x60 when conversation search is enabled. "
            "Use a result's source, revision and message IDs to request a bounded excerpt.\n"
        )
        return indexes

    def _links(self, documents):
        checked, missing = 0, []
        for source, data in documents.items():
            if source.startswith("10-Sources/"):
                data = data.split(_OWNER_NOTES.encode("utf-8"), 1)[0]
            for target in LINK_PATTERN.findall(data.decode("utf-8")):
                checked += 1
                if target.startswith("file:"):
                    if not self.originals.owns(target):
                        missing.append(source)
                    continue
                resolved = _relative_target(source, target)
                if resolved is None or (resolved not in documents and not self.path(resolved).is_file()):
                    missing.append(source)
        return checked, missing

    def _obsidian_policy(self, *, apply=False):
        path = self.path(".obsidian/core-plugins.json")
        if any(self.path(f".obsidian/{name}.json").exists() for name in ("sync", "publish")):
            raise PKVError("FORBIDDEN", "The private vault has Sync or Publish configuration. Keep this vault local.")
        existing = read_json(path) if path.exists() else None
        if existing is None:
            expected = _LOCAL_CORE_PLUGINS
        elif isinstance(existing, dict):
            expected = {**existing, "sync": False, "publish": False}
        elif isinstance(existing, list) and all(isinstance(item, str) for item in existing):
            expected = [name for name in existing if name not in ("sync", "publish")]
        else:
            raise PKVError("CONFLICT", "The private vault's Obsidian core plugin settings are malformed.")
        if apply and existing != expected:
            atomic_json(path, expected)
        return apply or existing == expected

    def build_locked(self):
        self._obsidian_policy(apply=True)
        registry = self._registry()
        notes = self.manual_notes(registry)
        documents, removed = {}, self.originals.open.removed()
        observations = {key: row for key, row in self.archive.latest_sources().items() if key not in removed}
        active_revisions = {}
        for identity, observation in sorted(observations.items()):
            record = self.archive.source(identity, observation["revision_id"])
            data, note = self._source_card(record, observation, registry.get(identity))
            documents[note["path"]] = data
            notes.append(note)
            active_revisions[identity] = record["revision_id"]
        missing_registered = set(registry) - {_properties(note)["id"] for note in notes}
        if missing_registered:
            raise PKVError("CONFLICT", "Registered notes are missing. Restore them before rebuilding.")
        # Topic pages cite summaries, and summaries cite source cards.
        sources = {*active_revisions, *(_properties(note)["id"] for note in notes)}
        for note in notes:
            props = _properties(note)
            if any(identity not in sources for identity in props.get("sources", [])):
                raise PKVError("CONFLICT", "A manual note references a source outside the vault registry.")
        card_paths = {unicodedata.normalize("NFKC", note["path"]).casefold() for note in notes}
        if len(card_paths) != len(notes):
            raise PKVError("CONFLICT", "Vault paths collide.")
        documents.update({path: text.encode("utf-8") for path, text in self._navigation(
            [note for note in notes if visible(note)]
        ).items()})
        registry_outputs = {
            registry_path(_properties(note)["id"], _properties(note)["type"]):
            canonical(_registry_record(note, active_revisions.get(_properties(note)["id"]))) + b"\n"
            for note in notes
        }
        checked, missing = self._links(documents)
        if missing:
            raise PKVError("CONFLICT", "A generated Markdown link failed validation before publication.")
        writes = self._materialize(documents, registry_outputs)
        return notes, observations, {"generated_links": checked, "files_changed": writes, "source_cards": len(observations)}

    def add_note(self, file, *, kind, title, status, sensitivity, tags, aliases, sources):
        inbox = self.root / "11-Inbox"
        file = file.absolute()
        if file.parent != inbox or file.suffix.lower() != ".md":
            raise PKVError("FORBIDDEN", "Manual additions must be Markdown files directly in the vault inbox.")
        ensure_plain_path(file)
        if not file.is_file() or file.stat().st_size > _MAX_NOTE_BYTES:
            raise PKVError("INVALID_INPUT", "The manual Markdown draft is missing or exceeds its size limit.")
        try:
            body = file.read_bytes().decode("utf-8")
        except UnicodeError as exc:
            raise PKVError("INVALID_INPUT", "The manual Markdown draft must use UTF-8.") from exc
        return self.register(
            body, kind=kind, title=title, status=status, sensitivity=sensitivity, tags=tags, aliases=aliases, sources=sources,
        )

    def register(self, body, *, kind, title, status, sensitivity="private", tags=(), aliases=(), sources=(),
                 origin=None, originals=(), proposal=None):
        """Add one approved note. Sensitive patterns are removed again at this last step."""
        if any(mark in body.casefold() for mark in ("<iframe", "<script", "<img", "<link", "![", "![[")):
            raise PKVError("FORBIDDEN", "Remove active or embedded media from the offline Markdown draft.")
        # Only this method may write archive links, and only after redaction.
        body, removed = redact(agent_text(body))
        title, extra = redact(title)
        removed += extra
        if any(not self.originals.owns(url) for _, url in originals):
            raise PKVError("INVALID_INPUT", "A note can only link to a readable original in the archive.")
        identity = PREFIXES[kind][0] + "_" + str(uuid.uuid4())
        path = note_path(kind, title, identity)
        now = utc_now()
        props = {
            "schema_version": 1, "id": identity, "type": kind, "title": title,
            "status": status, "sensitivity": sensitivity, "created_at": now, "updated_at": now,
            "revision": 1, "tags": [redact(item)[0] for item in tags], "aliases": [redact(item)[0] for item in aliases],
            "sources": list(sources),
        }
        if origin is not None:
            props["origin"] = origin
        if proposal is not None:
            props["proposal"] = proposal
        with writer_lock(self.lock):
            current = self._registry()
            if any(source not in current or current[source]["type"] != "source" for source in sources):
                raise PKVError("NOT_FOUND", "A referenced source card is missing.")
            lines = ["- " + link("Source card " + source, path, current[source]["path"]) for source in sources]
            lines += [original_line(label, path, url) for label, url in originals]
            related = "\n\n## Sources\n\n" + "\n".join(lines) + "\n" if lines else ""
            data = note_text(props, f"# {escaped(title)}\n\n{body}{related}").encode("utf-8")
            if len(data) > _MAX_NOTE_BYTES:
                raise PKVError("BUDGET_EXCEEDED", "This note exceeds the supported file limit.")
            note = _parse(data, path)
            atomic_bytes(self.path(path), data)
            atomic_json(self.path(registry_path(identity, kind)), _registry_record(note))
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})
        return {"id": identity, "path": path, "reindex_needed": True, "sensitive_details_removed": sum(removed.values())}

    def _free_path(self, folder, title, *, own_folder):
        """Topics get a folder each. Other generated notes are single files."""
        name, number = file_title(title), 1
        while True:
            choice = name if number == 1 else f"{name} {number}"
            taken = f"{folder}/{choice}" if own_folder else f"{folder}/{choice}.md"
            if not self.path(taken).exists():
                return f"{taken}/{choice}.md" if own_folder else taken
            number += 1

    def save_generated(self, kind, *, title, body, sources, origin, identity=None, expected=None, parent=None,
                       originals=(), hidden=False, extra=None, writer="local AI", category=None, categories=(), status="generated", figures=()):
        """Create or update an AI-written note, keeping the old version and the owner's notes."""
        title, body = redact(" ".join(title.split()))[0], redact(body)[0].strip()
        if any(not self.originals.owns(url) for _, url in originals):
            raise PKVError("INVALID_INPUT", "A note can only link to a readable original in the archive.")
        with writer_lock(self.lock):
            registry = self._registry()
            if any(source not in registry for source in sources):
                raise PKVError("NOT_FOUND", "A referenced source is missing.")
            before = raw = None
            if identity is not None:
                if identity not in registry or registry[identity]["type"] != kind:
                    raise PKVError("NOT_FOUND", "The note to update is missing.")
                path = registry[identity]["path"]
                raw = self._read(path)
                if raw is None:
                    raise PKVError("CONFLICT", "The note to update has no file.")
                before = _parse(raw, path)
                if expected is not None and before["properties"]["revision"] != expected:
                    raise PKVError("CONFLICT", "The note changed since it was read. Read it again before saving.")
            else:
                identity = PREFIXES[kind][0] + "_" + str(uuid.uuid4())
                folder = PREFIXES[kind][1]
                if parent is not None:
                    if parent not in registry or registry[parent]["type"] != kind:
                        raise PKVError("NOT_FOUND", "The parent page is missing.")
                    folder = registry[parent]["path"].rsplit("/", 1)[0]
                path = self._free_path(folder, title, own_folder=kind in _OWN_FOLDER)
            old = before["properties"] if before else {}
            now = utc_now()
            tags = old.get("tags", [])
            if category is not None:
                # Tags the owner added stay. Only the category is replaced.
                tags = [category, *(tag for tag in tags if tag not in categories)]
            props = {
                "schema_version": 1, "id": identity, "type": kind, "title": title, "status": status,
                "sensitivity": old.get("sensitivity", "private"), "created_at": old.get("created_at", now), "updated_at": now,
                "revision": old.get("revision", 0) + 1, "tags": tags, "aliases": old.get("aliases", []),
                "sources": list(dict.fromkeys(sources)), "origin": origin, "written_by": writer,
                "hidden_from_cloud": bool(hidden or old.get("hidden_from_cloud", False)), **(extra or {}),
            }
            # Properties the owner added in Obsidian stay.
            props.update({name: value for name, value in old.items() if name not in props})
            body, unknown = to_paths(body, path, {**self.code_paths(), **{key: row["path"] for key, row in registry.items()}})
            if unknown:
                raise PKVError("INVALID_INPUT", "Link only to existing notes, written as [label](note ID).")
            lines = []
            for source in props["sources"]:
                if registry[source]["type"] == "source":
                    lines.append("- " + link("Source card", path, registry[source]["path"]))
                else:
                    lines.append("- " + link(self.current_note(registry[source]["path"])["properties"]["title"], path, registry[source]["path"]))
            lines += [original_line(label, path, url) for label, url in originals]
            owner = before["body"].partition(_OWNER_NOTES)[2] if before is not None else ""
            # Only files this software cut out of an archived book are shown, never an address from the text.
            shown = "".join(f"![Page {page}]({name})\n\n*{escaped(caption)} (page {page})*\n\n" for name, page, caption in figures)
            text = f"# {escaped(title)}\n\n{body}\n\n" + (f"## Figures\n\n{shown}" if shown else "") + "## Sources\n\n" + "\n".join(lines) + "\n" + _OWNER_NOTES + owner
            data = note_text(props, text).encode("utf-8")
            if len(data) > _MAX_NOTE_BYTES:
                raise PKVError("BUDGET_EXCEEDED", "This note exceeds the supported file limit.")
            note = _parse(data, path)
            if raw is not None:
                self._keep_version(identity, old["revision"], raw)
            self.path(path).parent.mkdir(parents=True, exist_ok=True)
            atomic_bytes(self.path(path), data)
            target = self.path(registry_path(identity, kind))
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_json(target, _registry_record(note))
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})
        return {"id": identity, "revision": props["revision"], "path": path}

    def _keep_version(self, identity, revision, raw):
        folder = self.operations / "history" / identity
        ensure_plain_path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        atomic_bytes(folder / f"{revision}-{_hash(raw)[:8]}.md", raw)

    def merge_topic(self, identity, into):
        """Retire a topic whose content now lives in another one, and repoint links to it."""
        with writer_lock(self.lock):
            registry = self._registry()
            kind = registry.get(identity, {}).get("type")
            if identity == into or kind in (None, "source", "summary") or registry.get(into, {}).get("type") != kind:
                raise PKVError("NOT_FOUND", "Choose two different existing pages of the same type.")
            path = registry[identity]["path"]
            folder = self.path(path).parent
            if kind == "topic" and any(item.is_dir() for item in folder.iterdir()):
                raise PKVError("CONFLICT", "Merge or move this topic's subtopics first.")
            note = self.current_note(path)
            kept = self.current_note(registry[into]["path"])["properties"]["sources"]
            if set(note["properties"]["sources"]) - set(kept):
                raise PKVError("CONFLICT", "The remaining page must cover all of this page's sources first.")
            if note["body"].partition(_OWNER_NOTES)[2].strip():
                raise PKVError("CONFLICT", "The owner wrote notes on this page, so it was kept.")
            paths = {key: row["path"] for key, row in registry.items()}
            identities = {value: key for key, value in paths.items()}
            for key, row in registry.items():
                if row["type"] == "source" or key == identity:
                    continue
                raw = self._read(row["path"])
                text = to_ids(raw.decode("utf-8"), row["path"], identities)
                if f"]({identity})" in text:
                    self._keep_version(key, _parse(raw, row["path"])["properties"]["revision"], raw)
                    text = to_paths(text.replace(f"]({identity})", f"]({into})"), row["path"], paths)[0]
                    atomic_bytes(self.path(row["path"]), text.encode("utf-8"))
            self._keep_version(identity, note["properties"]["revision"], self._read(path))
            self.path(registry_path(identity, kind)).unlink()
            self.path(path).unlink()
            if kind == "topic" and not any(folder.iterdir()):
                folder.rmdir()
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})
        return {"merged": identity, "into": into}

    def remove_note(self, identity):
        """Take a note the owner no longer wants out of the vault. A copy stays in the history folder."""
        with writer_lock(self.lock):
            registry = self._registry()
            kind = registry.get(identity, {}).get("type")
            if kind in (None, "source", "topic", "book"):
                raise PKVError("NOT_FOUND", "Choose an existing note that is not a topic or source card.")
            path = registry[identity]["path"]
            identities = {row["path"]: key for key, row in registry.items()}
            for key, row in registry.items():
                if key == identity or row["type"] == "source":
                    continue
                note = self.current_note(row["path"])
                if identity in note["properties"].get("sources", []) or f"]({identity})" in to_ids(note["body"], row["path"], identities):
                    raise PKVError("CONFLICT", "Other notes link to this one. Change those first.")
            raw = self._read(path)
            self._keep_version(identity, _parse(raw, path)["properties"]["revision"], raw)
            self.path(registry_path(identity, kind)).unlink()
            self.path(path).unlink()
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})
        return {"removed": identity, "copy": "kept_in_history"}

    def move_topic(self, identity, parent=None):
        """Put a topic, with its subtopics, under another topic or at the top level, in a folder named after its title."""
        with writer_lock(self.lock):
            registry = self._registry()
            if registry.get(identity, {}).get("type") != "topic" or (
                parent is not None and registry.get(parent, {}).get("type") != "topic"
            ):
                raise PKVError("NOT_FOUND", "That topic does not exist.")
            path = registry[identity]["path"]
            old = path.rsplit("/", 1)[0]
            above = PREFIXES["topic"][1] if parent is None else registry[parent]["path"].rsplit("/", 1)[0]
            if above == old or above.startswith(old + "/"):
                raise PKVError("INVALID_INPUT", "A topic cannot move under itself or its own subtopic.")
            title = self.current_note(path)["properties"]["title"]
            if path == f"{above}/{file_title(title)}/{file_title(title)}.md":
                return {"id": identity, "path": path}
            target = self._free_path(above, title, own_folder=True)
            new = target.rsplit("/", 1)[0]
            before = {**self.code_paths(), **{key: row["path"] for key, row in registry.items()}}
            after = {
                key: target if key == identity else new + value[len(old):] if value.startswith(old + "/") else value
                for key, value in before.items()
            }
            identities = {value: key for key, value in before.items()}
            # Work out every changed page first, so a problem is found before any file moves.
            changed = {}
            for key, row in registry.items():
                if row["type"] == "source":
                    continue
                raw = self._read(before[key])
                text = to_paths(to_ids(raw.decode("utf-8"), before[key], identities), after[key], after)[0].encode("utf-8")
                if text != raw or before[key] != after[key]:
                    changed[key] = raw, text
                    _parse(text, after[key])
            for key, (raw, _) in changed.items():
                self._keep_version(key, _parse(raw, before[key])["properties"]["revision"], raw)
            self.path(old).rename(self.path(new))
            leftover = self.path(f"{new}/{path.rsplit('/', 1)[1]}")
            if leftover != self.path(target):
                leftover.rename(self.path(target))
            for key, (_, text) in changed.items():
                atomic_bytes(self.path(after[key]), text)
                atomic_json(self.path(registry_path(key, registry[key]["type"])), _registry_record(_parse(text, after[key])))
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})
        return {"id": identity, "path": target}

    def remove_source(self, identity):
        """Take the card of a conversation out of the vault, unless a note is built on it."""
        with writer_lock(self.lock):
            registry = self._registry()
            row = registry.get(identity)
            if row is None:
                return
            for key, other in registry.items():
                if key != identity and identity in self.current_note(other["path"])["properties"].get("sources", []):
                    raise PKVError("CONFLICT", "A note is built on this conversation. Remove that note first.")
            raw = self._read(row["path"])
            if raw is not None:
                self._keep_version(identity, _parse(raw, row["path"])["properties"]["revision"], raw)
                self.path(row["path"]).unlink()
            self.path(registry_path(identity, "source")).unlink()
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})

    def link_originals(self, targets, moved=None):
        """Point the notes' original links at the vault archive. targets maps each old file link to its new target.
        moved maps the old path of a renamed archive file to its new path."""
        def follow(match):
            new = (moved or {}).get(_relative_target(row["path"], match[1]))
            return "](" + link("", row["path"], new).partition("](")[2] if new else match[0]

        changed = 0
        with writer_lock(self.lock):
            for identity, row in self._registry().items():
                raw = self._read(row["path"])
                if raw is None or row["type"] == "source":
                    continue
                text = raw.decode("utf-8")
                known, sources = dict(targets), _parse(raw, row["path"])["properties"].get("sources", [])
                if row["type"] == "summary" and len(sources) == 1 and self.originals.open.source(sources[0]):
                    # Its link may open a copy of an earlier version of the conversation.
                    known.update({url: self.originals.open.source(sources[0]) for label, url in re.findall(
                        r"(?m)^- \[([^\]\n]*)\]\((file:[^)\n]*)\)", text) if label == "View original" and not url.endswith(".pdf")})
                new = re.sub(r"(?m)^- \[([^\]\n]*)\]\((file:[^)\n]*)\)", lambda match: (
                    original_line(match[1], row["path"], known[match[2]]) if match[2] in known else match[0]), text)
                new = re.sub(r"\]\(([^)\s]+)\)", follow, new) if moved else new
                if new != text:
                    self._keep_version(identity, _parse(raw, row["path"])["properties"]["revision"], raw)
                    atomic_bytes(self.path(row["path"]), new.encode("utf-8"))
                    changed += 1
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})
        return changed

    def repair_links(self):
        """Write every link between notes again in the form Obsidian can follow. The text stays the same."""
        fixed = 0
        with writer_lock(self.lock):
            paths = {key: row["path"] for key, row in self._registry().items()}
            identities = {value: key for key, value in paths.items()}
            for key, path in paths.items():
                raw = self._read(path)
                if raw is None or key.startswith("src_"):
                    continue
                text = to_paths(to_ids(raw.decode("utf-8"), path, identities), path, paths)[0].encode("utf-8")
                if text != raw:
                    _parse(text, path)
                    atomic_bytes(self.path(path), text)
                    fixed += 1
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})
        return {"notes_fixed": fixed}

    def set_hidden(self, identity, hidden):
        with writer_lock(self.lock):
            registry = self._registry()
            if registry.get(identity, {}).get("type") in (None, "source"):
                raise PKVError("NOT_FOUND", "Choose an existing note. Source cards are already hidden.")
            path = registry[identity]["path"]
            note = self.current_note(path)
            props = {**note["properties"], "hidden_from_cloud": hidden}
            for field in ("created_at", "updated_at"):
                props[field] = props[field] if isinstance(props[field], (str, type(None))) else props[field].isoformat()
            data = (note_text(props, "") + note["body"].removeprefix("\n")).encode("utf-8")
            _parse(data, path)
            atomic_bytes(self.path(path), data)
            atomic_json(self.operations / "vault-search-dirty.json", {"schema_version": 1})
        return {"id": identity, "hidden_from_cloud": hidden}

    def read_registered(self):
        registry = self._registry()
        notes = []
        for identity, info in sorted(registry.items()):
            raw = self._read(info["path"])
            if raw is None:
                raise PKVError("CONFLICT", "A registered vault note is missing.")
            note = _parse(raw, info["path"])
            props = _properties(note)
            if props["id"] != identity or props["type"] != info["type"]:
                raise PKVError("CONFLICT", "Vault note identity disagrees with its registry.")
            version = info.get("source_revision")
            if version and props.get("source_revision") != version:
                raise PKVError("CONFLICT", "Source-card revision disagrees with its registry.")
            notes.append(note)
        return notes

    def current_note(self, relative):
        raw = self._read(relative)
        return _parse(raw, relative) if raw is not None else None

    def home_index(self):
        raw = self._read("INDEX.md")
        ensure_plain_path(self.state_path)
        state = read_json(self.state_path) if self.state_path.is_file() else {}
        if raw is None or self._managed_hash(raw, "INDEX.md") != state.get("INDEX.md"):
            raise PKVError("STALE_INDEX", "The generated vault index needs rebuilding.")
        return raw.decode("utf-8")

    def graph_check(self):
        """Find what looks wrong in Obsidian's graph: links that lead nowhere, and files with no link at all."""
        def shown(path):
            return not path.startswith(("09-Indexes/", "10-Sources/", "11-Inbox/", "99-System/", ".")) and path not in (*VAULT_FILES, "INDEX.md")

        rows = self._registry().values()
        private = {row["path"] for row in rows if (note := self.current_note(row["path"])) and note["properties"].get("hidden_from_cloud")}
        broken, linked = set(), set()
        files = {file.relative_to(self.root).as_posix() for file in self.root.rglob("*") if file.is_file()}
        notes = {row["path"] for row in rows if row["type"] != "source"}
        for path in sorted(notes | {path for path in files if path.startswith(FOLDER + "/") and path.endswith(".md")}):
            text = self.current_note(path)["body"] if path in notes else self.root.joinpath(path).read_text(encoding="utf-8")
            # Links inside code are not links: first whole blocks, then code within a line.
            text = re.sub(r"(?ms)^\s{0,3}(`{3,}|~{3,}).*?(?:^\s{0,3}\1[`~]*\s*$|\Z)", "", text)
            text = re.sub(r"(`+)(?!`).*?(?<!`)\1(?!`)", "", text)
            targets = [*LINK_PATTERN.findall(text), *re.findall(r"!\[[^\]\n]*\]\(([^)\s]+)\)", text)]
            for target in targets:
                if re.match(r"[a-z]+:", target):
                    continue
                resolved = _relative_target(path, target)
                if resolved is None or not self.path(resolved).is_file():
                    broken.add(path)
                elif path in notes and shown(resolved) and resolved != path:
                    linked.update((path, resolved))
            if re.search(r"(?<!\\)\[\[[^\]\n]+\]\]", text):
                broken.add(path)
        return {"pages_with_broken_links": sorted(broken - private), "unlinked_files": {
            path: self.root.joinpath(path).stat().st_size for path in sorted(files - linked - private) if shown(path)}}

    def validate(self):
        with writer_lock(self.lock):
            notes = self.read_registered()
            known = {_properties(note)["id"] for note in notes}
            issues = []
            if not self._obsidian_policy():
                issues.append("obsidian_remote_plugins_enabled")
            for note in notes:
                props = _properties(note)
                if any(source not in known for source in props.get("sources", [])):
                    issues.append("missing_source_reference")
                if props["type"] == "source":
                    self.archive.source(props["id"], props["source_revision"])
            ensure_plain_path(self.state_path)
            generated = read_json(self.state_path) if self.state_path.exists() else {}
            docs = {}
            for path, expected in generated.items():
                if not path.endswith(".md"):
                    continue
                raw = self._read(path)
                if raw is None or self._managed_hash(raw, path) != expected:
                    issues.append("generated_file_changed")
                else:
                    docs[path] = raw
            count, missing = self._links(docs)
            issues.extend("generated_link_missing" for _ in missing)
            issues.extend("vault_archive_file_missing" for _ in self.originals.open.missing())
            totals = Counter(_properties(note)["type"] for note in notes)
            return {
                "valid": not issues and bool(generated), "notes": len(notes), "by_type": dict(totals),
                "visible_notes": sum(visible(note) for note in notes), "generated_links_checked": count,
                "issues": dict(Counter(issues)),
            }
