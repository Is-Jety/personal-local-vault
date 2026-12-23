"""The organizing job: any AI reads approved summaries and maintains topic pages.

The software enforces page length, source links, and versions. Judging what
belongs together is left to the AI, and every earlier version of a page is kept.
"""
import re
from pathlib import Path

from .errors import PKVError
from .index.search import refresh
from .originals import agent_text
from .vault.markdown import GENERIC, LINK_PATTERN, STATUSES, to_ids
from .vault.service import _OWNER_NOTES, cloud_ids, visible

PAGE_CHARS = 10_000
CATEGORIES = ("project", "idea", "concept", "research", "troubleshooting", "how-to")
GUIDE = Path(__file__).with_name("filing-guide.md").read_text(encoding="utf-8")


def _notes(vault, cloud):
    notes = vault.read_registered()
    allowed = cloud_ids(notes) if cloud else {note["properties"]["id"] for note in notes if visible(note)}
    return notes, {note["properties"]["id"]: note for note in notes if note["properties"]["id"] in allowed}


def open_codes(vault, cloud, allowed):
    """Codes of the whole books and conversations a note may link to. Hiding a note hides the conversation behind it."""
    codes = vault.originals.open.codes()
    if not cloud:
        return codes
    hidden = {source for note in vault.read_registered() if note["properties"]["type"] != "source" and note["properties"]["id"] not in allowed
              for source in note["properties"].get("sources", [])}
    return {code: row for code, row in codes.items() if row["source"] not in hidden}


def _body(note):
    """The part an AI writes: between the title and the generated source list."""
    text = note["body"].partition(_OWNER_NOTES)[0].strip()
    text = text.partition("\n")[2] if text.startswith("# ") else text
    text = text.rpartition("\n## Sources\n")[0]
    if note["properties"].get("figures"):
        text = text.rpartition("\n## Figures\n")[0]
    return text.strip()


def _parent(note, topics):
    folder = note["path"].rsplit("/", 2)[0]
    return next((key for key, other in topics.items() if other["path"].rsplit("/", 1)[0] == folder), None)


# Notes an AI draws out of summaries. Each kind has its own folder.
KINDS = ("project", "idea", "concept", "research", "decision", "question", "requirement")


def _material(note):
    """Notes that hold original material: summaries, and notes the owner added."""
    props = note["properties"]
    return props["type"] == "summary" or (props["type"] not in ("source", "topic", "book") and "written_by" not in props)


def _category(note):
    return next((tag for tag in note["properties"].get("tags", []) if tag in CATEGORIES), None)


def plain(body):
    """The body as checked for HTML: a placeholder such as <name> inside inline code is harmless."""
    return re.sub(r"`[^`\n]+`", lambda match: match[0].replace("<", " "), body)


def topics(vault, cloud, page_chars=PAGE_CHARS):
    _, allowed = _notes(vault, cloud)
    rows = {key: note for key, note in allowed.items() if note["properties"]["type"] == "topic"}
    return {"page_character_limit": page_chars, "topics": [
        {"id": key, "title": note["properties"]["title"], "category": _category(note), "parent_id": _parent(note, rows),
         "characters": len(_body(note)),
         "sources": len(note["properties"]["sources"]), "revision": note["properties"]["revision"]}
        for key, note in sorted(rows.items(), key=lambda item: item[1]["path"].casefold())
    ]}


def unorganized(vault, cloud, limit=50):
    """Approved notes that no topic uses, or that changed after the topic did."""
    _, allowed = _notes(vault, cloud)
    used = {}
    for note in allowed.values():
        if note["properties"]["type"] == "topic":
            for source in note["properties"]["sources"]:
                used[source] = max(used.get(source, ""), str(note["properties"]["updated_at"]))
    rows = [
        {"id": key, "title": note["properties"]["title"], "type": note["properties"]["type"], "characters": len(note["body"]),
         "date": note["properties"].get("conversation_date") or str(note["properties"]["created_at"])[:10],
         "reason": "changed" if key in used else "new"}
        for key, note in allowed.items() if _material(note)
        and str(note["properties"]["updated_at"]) > used.get(key, "")
    ]
    rows.sort(key=lambda row: (row["date"], row["id"]))
    return {"total": len(rows), "notes": rows[:limit]}


def read_note(vault, cloud, identity, kinds=("topic", "summary", "book", *KINDS)):
    """Read a whole page in the form that the save tools accept."""
    _, allowed = _notes(vault, cloud)
    note = allowed.get(identity)
    if note is None or note["properties"]["type"] not in kinds:
        raise PKVError("NOT_FOUND", "That note does not exist.")
    props = note["properties"]
    paths = {other["path"]: key for key, other in allowed.items()} | {row["path"]: code for code, row in open_codes(vault, cloud, allowed).items()}
    return {
        "id": identity, "type": props["type"], "title": props["title"], "status": props["status"], "category": _category(note),
        "revision": props["revision"], "sources": props.get("sources", []) if props["type"] != "summary" else [],
        "body": agent_text(to_ids(_body(note), note["path"], paths)), "owner_notes": note["body"].partition(_OWNER_NOTES)[2].strip(),
    }


def read_topic(vault, cloud, identity):
    return read_note(vault, cloud, identity, ("topic",))


def check_body(body, page_chars):
    if len(body) > page_chars:
        raise PKVError("BUDGET_EXCEEDED", f"This page has {len(body)} characters and the limit is {page_chars}. Move sections into subtopics.")
    found = re.search(r"<[a-z/!?]|!\[|\bfile:|archive[/\\]originals", plain(body), re.I)
    if found:
        raise PKVError("FORBIDDEN", f"Use plain Markdown without HTML, embeds or archive links. Remove or reword: {found[0]}")
    if any(line.startswith("# ") or line.strip().casefold() in ("## sources", "## owner notes", "## figures") for line in body.splitlines()):
        raise PKVError("INVALID_INPUT", "Leave out the title, Sources, Figures and Owner notes headings.")


def list_notes(vault, cloud, kind=None):
    """List the notes drawn out of summaries, so that a new one does not repeat an old one."""
    _, allowed = _notes(vault, cloud)
    return {"notes": [
        {"id": key, "type": note["properties"]["type"], "title": note["properties"]["title"], "status": note["properties"]["status"],
         "revision": note["properties"]["revision"]}
        for key, note in sorted(allowed.items(), key=lambda item: item[1]["path"].casefold())
        if note["properties"]["type"] in KINDS and kind in (None, note["properties"]["type"])
    ]}


def save_note(vault, cloud, *, kind, title, body, sources, status, note_id=None, revision=None, page_chars=PAGE_CHARS):
    _, allowed = _notes(vault, cloud)
    body = body.strip()
    if kind not in KINDS or not title.strip() or len(title) > 100 or not body or not sources:
        raise PKVError("INVALID_INPUT", "A note needs a known type, a short title, a body and at least one summary as its source.")
    choices = STATUSES.get(kind, GENERIC)
    if status not in choices:
        raise PKVError("INVALID_INPUT", f"Choose a status for this type: {', '.join(sorted(choices))}.")
    check_body(body, page_chars)
    if any(key not in allowed or not _material(allowed[key]) for key in sources):
        raise PKVError("NOT_FOUND", "Sources must be IDs of approved notes, such as summaries.")
    links = LINK_PATTERN.findall(body)
    codes = open_codes(vault, cloud, allowed)
    missing = [key for key in links if key not in allowed and key not in codes]
    if missing:
        raise PKVError("INVALID_INPUT", f"Link only to existing notes, written as [label](note ID). Unknown: {missing[0]}")
    if not any(allowed[key]["properties"]["type"] == "topic" for key in links if key in allowed):
        raise PKVError("INVALID_INPUT", "Link to the topic this note belongs to.")
    if note_id is not None and (note_id not in allowed or revision is None):
        raise PKVError("INVALID_INPUT", "To update a note, give its ID and the revision you read.")
    if note_id is None:
        same = [key for key, note in allowed.items() if note["properties"]["type"] == kind
                and note["properties"]["title"].casefold() == title.strip().casefold()]
        if same:
            raise PKVError("CONFLICT", f"Note {same[0]} already has this title. Update it instead.")
    origins = {allowed[key]["properties"].get("origin") for key in sources}
    saved = vault.save_generated(
        kind, title=title, body=body, sources=sources, identity=note_id, expected=revision, status=status,
        origin="shared-intake" if origins == {"shared-intake"} else "archive", writer="cloud AI" if cloud else "local AI",
    )
    refresh(vault)
    return {"id": saved["id"], "revision": saved["revision"], "characters": len(body)}


def save_topic(vault, cloud, *, title, body, sources, category=None, topic_id=None, revision=None, parent_id=None,
               page_chars=PAGE_CHARS):
    notes, allowed = _notes(vault, cloud)
    body = body.strip()
    if not title.strip() or len(title) > 100 or not body or not sources:
        raise PKVError("INVALID_INPUT", "A topic needs a short title, a body and at least one source note.")
    if category not in (None, *CATEGORIES):
        raise PKVError("INVALID_INPUT", "Choose one of these categories: " + ", ".join(CATEGORIES) + ".")
    check_body(body, page_chars)
    if any(key not in allowed or not _material(allowed[key]) for key in sources):
        raise PKVError("NOT_FOUND", "Sources must be IDs of approved notes, such as summaries.")
    codes = open_codes(vault, cloud, allowed)
    if any(key not in allowed and key not in codes for key in LINK_PATTERN.findall(body)):
        raise PKVError("INVALID_INPUT", "Link only to existing notes, written as [label](note ID).")
    if parent_id is not None and (parent_id not in allowed or topic_id is not None):
        raise PKVError("INVALID_INPUT", "Give an existing parent topic, and only when creating a page.")
    if topic_id is not None:
        if topic_id not in allowed or revision is None:
            raise PKVError("INVALID_INPUT", "To update a topic, give its ID and the revision you read.")
        elsewhere = {
            key for note in notes if note["properties"]["type"] == "topic" and note["properties"]["id"] != topic_id
            for key in note["properties"]["sources"]
        }
        if set(allowed[topic_id]["properties"]["sources"]) - set(sources) - elsewhere:
            raise PKVError("CONFLICT", "This would leave a source note in no topic. Keep it here or place it in another topic first.")
    else:
        same = [key for key, note in allowed.items() if note["properties"]["type"] == "topic"
                and note["properties"]["title"].casefold() == title.strip().casefold()]
        if same and parent_id is None:
            raise PKVError("CONFLICT", f"Topic {same[0]} already has this title. Update it instead.")
    if not cloud:
        shown = cloud_ids(notes)
        shown |= set(open_codes(vault, True, shown))
        linked = {*LINK_PATTERN.findall(body), *([parent_id] if parent_id else [])}
        if set(sources) <= shown and linked - shown:
            raise PKVError("INVALID_INPUT", "This page would be readable by cloud models but names a note hidden from them.")
    origins = {allowed[key]["properties"].get("origin") for key in sources}
    saved = vault.save_generated(
        "topic", title=title, body=body, sources=sources, identity=topic_id, expected=revision, parent=parent_id,
        origin="shared-intake" if origins == {"shared-intake"} else "archive", writer="cloud AI" if cloud else "local AI", category=category, categories=CATEGORIES,
    )
    refresh(vault)
    return {"id": saved["id"], "revision": saved["revision"], "characters": len(body)}


def merge_topic(vault, cloud, topic_id, into_id):
    _, allowed = _notes(vault, cloud)
    if topic_id not in allowed or into_id not in allowed:
        raise PKVError("NOT_FOUND", "That page does not exist.")
    if "written_by" not in allowed[topic_id]["properties"]:
        raise PKVError("FORBIDDEN", "Only the owner can retire a note they added.")
    result = vault.merge_topic(topic_id, into_id)
    refresh(vault)
    return result


def move_topic(vault, cloud, topic_id, parent_id=None):
    _, allowed = _notes(vault, cloud)
    if topic_id not in allowed or (parent_id is not None and parent_id not in allowed):
        raise PKVError("NOT_FOUND", "That topic does not exist.")
    result = vault.move_topic(topic_id, parent_id)
    refresh(vault)
    return {"id": result["id"], "parent_id": parent_id}
