from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from itertools import zip_longest

from ..encoding import digest
from ..errors import PKVError
from ..vault.markdown import SECRET

SEGMENTER = "archive-turns-v1"
PRIMARY_BYTES = 1450
OVERLAP_BYTES = 180


@dataclass(frozen=True)
class Span:
    message_id: str
    role: str
    part_index: int
    start: int
    text: str


@dataclass(frozen=True)
class Segment:
    id: str
    source_id: str
    revision_id: str
    branch: str
    spans: tuple[Span, ...]
    previous: Span | None


def _clip(text, start, limit):
    # A UTF-8 byte boundary also bounds the cost of multilingual input.
    raw = text[start:start + limit].encode("utf-8")[:limit]
    view = raw.decode("utf-8", errors="ignore")
    if start + len(view) < len(text):
        split = max(view.rfind("\n"), view.rfind(". "), view.rfind(" "))
        if split >= len(view) // 2:
            view = view[:split + 1]
    return view


def _groups(record):
    if not record.get("topology_known"):
        return [("export-order", record["messages"])]
    messages = record["messages"]
    child_counts = Counter(parent for message in messages for parent in message["parent_ids"])
    album = {}
    grouped = defaultdict(list)
    for message in messages:
        identity = message["message_id"]
        parents = message["parent_ids"]
        parent = parents[0] if len(parents) == 1 else None
        branch = album[parent] if parent in album and child_counts[parent] == 1 else identity
        album[identity] = branch
        grouped[branch].append(message)
    return list(grouped.items())


def segment(record):
    coverage = []
    chunks = []
    for branch, messages in _groups(record):
        spans = []
        pending_bytes = 0
        overlap = None

        def emit():
            nonlocal overlap, pending_bytes
            if not spans:
                return
            source = record["source_id"]
            revision = record["revision_id"]
            identity = "seg_" + digest([
                SEGMENTER, revision, branch, [asdict(span) for span in spans],
            ])
            chunks.append(Segment(identity, source, revision, branch, tuple(spans), overlap))
            final = spans[-1]
            tail = final.text.encode("utf-8")[-OVERLAP_BYTES:].decode("utf-8", errors="ignore")
            overlap = Span(final.message_id, final.role, final.part_index,
                           final.start + len(final.text) - len(tail), tail)
            spans.clear()
            pending_bytes = 0

        for message in messages:
            if not message["parts"]:
                coverage.append({"message_id": message["message_id"], "part_index": None, "status": "no_parts"})
            for index, part in enumerate(message["parts"]):
                row = {"message_id": message["message_id"], "part_index": index}
                coverage.append(row)
                text = part.get("text")
                if message["role"] not in ("user", "assistant"):
                    row["status"] = "excluded_role"
                    continue
                if part["type"] not in ("text", "code") or not isinstance(text, str):
                    row["status"] = "nontext"
                    continue
                if not text.strip():
                    row["status"] = "empty"
                    continue
                if SECRET.search(text):
                    row["status"] = "restricted_pattern"
                    continue
                row.update(status="segmented", bytes=len(text.encode("utf-8")))
                position = 0
                while position < len(text):
                    if pending_bytes and PRIMARY_BYTES - pending_bytes < 180:
                        emit()
                    budget = PRIMARY_BYTES - pending_bytes
                    content = _clip(text, position, budget)
                    if not content:
                        emit()
                        continue
                    spans.append(Span(message["message_id"], message["role"], index, position, content))
                    position += len(content)
                    pending_bytes += len(content.encode("utf-8"))
                    if position < len(text):
                        emit()
        emit()
    return chunks, coverage


def plan(archive, *, provider, account, source_ids, max_sources, max_chunks):
    if not 1 <= max_sources <= 5 or not 1 <= max_chunks <= 25:
        raise PKVError("INVALID_INPUT", "A pilot supports 1–5 sources and 1–25 chunks.")
    observations = archive.latest_sources()
    available = {
        identity: row for identity, row in observations.items()
        if row["provider"] == provider and row["account_alias"] == account
    }
    if source_ids:
        selected = tuple(dict.fromkeys(source_ids))
        if len(selected) > max_sources or any(identity not in available for identity in selected):
            raise PKVError("INVALID_INPUT", "The selected source IDs exceed the pilot scope or belong to another account.")
    else:
        # Read only batch metadata for unsampled sources.
        batches = {}
        choices = []
        for identity, observation in available.items():
            batch = observation["batch_id"]
            if batch not in batches:
                batches[batch] = {
                    row["source_id"]: row.get("messages", 0)
                    for row in archive.manifest(batch)["records"] if row["disposition"] in ("parsed", "duplicate")
                }
            count = batches[batch].get(identity, 0)
            if count:
                choices.append((count, identity))
        choices.sort()
        take = min(len(choices), max_sources)
        selected = tuple(
            choices[(index * (len(choices) - 1)) // max(1, take - 1)][1] for index in range(take)
        )
    if not selected:
        raise PKVError("NOT_FOUND", "The selected local account has no eligible conversations.")
    queues, source_coverage = [], []
    for identity in selected:
        revision = available[identity]["revision_id"]
        chunks, coverage = segment(archive.source(identity, revision))
        queues.append(chunks)
        source_coverage.append({
            "source_id": identity, "revision_id": revision, "chunks_available": len(chunks), "parts": coverage,
        })
    ordered = [chunk for group in zip_longest(*queues) for chunk in group if chunk is not None]
    return ordered[:max_chunks], source_coverage, len(ordered)
