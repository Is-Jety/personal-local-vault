"""Read one Google Keep note from a Takeout JSON file. The owner wrote all of it."""
from datetime import datetime, timezone

from ..errors import PKVError

KIND = "google-keep-note-v1"
PROVIDER = "google-keep"


def _date(value):
    if type(value) is not int or value <= 0:
        return None
    return datetime.fromtimestamp(value / 1_000_000, timezone.utc).isoformat().replace("+00:00", "Z")


def is_note(row):
    return isinstance(row, dict) and "userEditedTimestampUsec" in row and (
        isinstance(row.get("textContent"), str) or isinstance(row.get("listContent"), list)
    )


def read_note(row):
    """Turn a note into a conversation with one message by the owner."""
    text = row.get("textContent") or "\n".join(
        f"- [{'x' if item.get('isChecked') else ' '}] {item.get('text', '')}" for item in row.get("listContent") or [] if isinstance(item, dict)
    )
    created, edited = _date(row.get("createdTimestampUsec")), _date(row["userEditedTimestampUsec"])
    title = row.get("title") if isinstance(row.get("title"), str) else ""
    # Keep gives notes no ID. The creation time in microseconds stays the same when a note is edited.
    identity = f"keep-{row.get('createdTimestampUsec') or row['userEditedTimestampUsec']}"
    return {
        "id": identity, "title": title.strip() or None, "created_at": created or edited, "updated_at": edited,
        "collection_method": "google_takeout",
        "messages": [{"id": identity + "-text", "role": "user", "created_at": edited, "content": [{"type": "text", "text": text}]}]
        if text.strip() else [],
    }


def import_notes(archive, account):
    """Archive every Keep note in Shared Intake/Keep. The files stay until the owner is happy with the result."""
    folder = archive.config.root / "intake" / "Shared Intake" / "Keep"
    if not folder.is_dir():
        raise PKVError("NOT_FOUND", "Put the Keep files from Google Takeout in Shared Intake/Keep first.")
    counts = {"archived": 0, "already_archived": 0, "not_readable": 0}
    for path in sorted(folder.glob("*.json")):
        manifest, duplicate = archive.add(path, PROVIDER, account)
        state = "already_archived" if duplicate else "archived"
        counts[state if manifest["parse_state"] == "parsed" else "not_readable"] += 1
    return counts
