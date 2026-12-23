import hashlib
import os
import tempfile
from pathlib import Path

from .config import ensure_plain_path
from .errors import PKVError
from .normalize.record import MESSAGE_ID


def excerpt(record, message_id, part_index, start, end, limit):
    if not MESSAGE_ID.fullmatch(message_id) or min(start, part_index) < 0 or not 1 <= limit <= 8000:
        raise PKVError("INVALID_INPUT", "Supply a valid message ID, offsets, part index and excerpt limit.")
    message = next((item for item in record["messages"] if item["message_id"] == message_id), None)
    if message is None or part_index >= len(message["parts"]):
        raise PKVError("NOT_FOUND", "Message or part not found in the supplied revision.")
    part = message["parts"][part_index]
    text = part.get("text")
    if not isinstance(text, str):
        raise PKVError("UNSUPPORTED_FORMAT", "The supplied part has no text representation.")
    end = len(text) if end is None else end
    if not start <= end <= len(text):
        raise PKVError("INVALID_INPUT", "Excerpt offsets are outside the supplied part.")
    stop = min(end, start + limit)
    span = text[start:stop]
    return {
        "source_id": record["source_id"], "revision_id": record["revision_id"],
        "message_id": message_id, "role": message["role"], "part_index": part_index,
        "start": start, "end": stop, "text": span,
        "span_sha256": hashlib.sha256(span.encode("utf-8")).hexdigest(),
        "next_start": stop if stop < end else None, "raw_locator": message["raw_locator"],
    }


def render(record, root, requested):
    directory = root / "operations" / "transcripts"
    ensure_plain_path(directory)
    path = requested if requested.is_absolute() else directory / requested
    path = Path(os.path.abspath(path))
    if path.parent != directory or path.suffix.lower() not in (".txt", ".md"):
        raise PKVError("FORBIDDEN", "Choose a .txt or .md filename inside operations/transcripts.")
    ensure_plain_path(path)
    stage = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".pkv-", mode="w", encoding="utf-8", newline="\n", delete=False,
        ) as handle:
            stage = Path(handle.name)
            markdown = path.suffix.lower() == ".md"
            for line in (record["source_id"], record["revision_id"], ""):
                handle.write(("    " if markdown and line else "") + line + "\n")
            for message in record["messages"]:
                parents = ", ".join(message["parent_ids"]) or "none supplied"
                header = f'{message["message_id"]} ({message["role"]}) · parents {parents}'
                handle.write(("    " if markdown else "") + header + "\n")
                for part in message["parts"]:
                    text = part.get("text")
                    if text is None:
                        text = f'[{part["type"]}]'
                    if markdown:
                        for line in text.splitlines():
                            handle.write("    " + line + "\n")
                    else:
                        handle.write(text + "\n")
                handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        try:
            if os.name == "nt":
                os.rename(stage, path)
            else:
                os.link(stage, path)
        except FileExistsError as exc:
            raise PKVError("CONFLICT", "A transcript already exists at that path.") from exc
    finally:
        if stage is not None:
            stage.unlink(missing_ok=True)
    return {"output": path.name, "messages": len(record["messages"])}
