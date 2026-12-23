"""Per-segment decoding schema that offers only verbatim, unique source passages.

This narrows what the model can generate. Acceptance still depends on the
static schema and the independent checks in validate.py.
"""
import copy
import hashlib
import json
import re

from ..vault.markdown import SECRET
from .cues import explicit_choice, salient, someone_else
from .validate import SCHEMA

CONSTRAINT = "verbatim-passages-v4"
MIN_CHARS, MAX_CHARS = 8, 180
CONTEXT_CHARS = 20
_SENTENCE = re.compile(r"[^\n]+?(?:[.!?。！？]+[\"'”’)*_]*(?=\s|$)|(?<=[。！？])|(?=\n|$))")
_BREAK = re.compile(r"[,;:—–，；：]\s*|\s+")
_SPEAKER_KINDS = {
    role: [kind for kind in SCHEMA["properties"]["candidates"]["items"]["properties"]["claims"]["items"]
           ["properties"]["kind"]["enum"] if kind.startswith(role + "_") or not kind.startswith(("user_", "assistant_"))]
    for role in ("user", "assistant")
}


def _pieces(sentence):
    while len(sentence) > MAX_CHARS:
        window = sentence[:MAX_CHARS]
        cuts = [match.end() for match in _BREAK.finditer(window) if match.end() >= MAX_CHARS // 3]
        # Prefer clause punctuation to a bare space.
        clauses = [cut for cut in cuts if window[:cut].rstrip()[-1:] in ",;:—–，；："]
        cut = (clauses or cuts or [MAX_CHARS])[-1]
        yield sentence[:cut]
        sentence = sentence[cut:]
    yield sentence


def passages(text):
    """Return exact substrings that occur once and satisfy the quote limits."""
    parts = [piece.strip() for match in _SENTENCE.finditer(text) for piece in _pieces(match.group())]
    parts = [part for part in parts if part]
    found = []
    cursor = 0
    spans = []
    for part in parts:
        start = text.index(part, cursor)
        cursor = start + len(part)
        spans.append((start, cursor))
    for index, (start, end) in enumerate(spans):
        # Extend short or repeated passages with their neighbours until they are unique
        # and carry enough context to review.
        first = last = index
        usable = None
        while True:
            quote = text[start:end]
            if len(quote) > MAX_CHARS:
                break
            if len(quote) >= MIN_CHARS and text.find(quote) == text.rfind(quote):
                usable = quote
                if len(quote) >= CONTEXT_CHARS:
                    break
            if last + 1 < len(spans):
                last += 1
                end = spans[last][1]
            elif first > 0:
                first -= 1
                start = spans[first][0]
            else:
                break
        if usable and usable not in found and any(char.isalnum() for char in usable) and not SECRET.search(usable):
            found.append(usable)
    return found


def _groups(atom):
    """Pair each set of passages with the claim kinds its wording allows."""
    kinds = _SPEAKER_KINDS[atom.role]
    groups = {}
    for quote in passages(atom.text):
        allowed = kinds
        if atom.role == "user":
            start = atom.text.index(quote)
            if someone_else(atom.text, start, start + len(quote)):
                allowed = [kind for kind in kinds if not kind.startswith("user_")]
            else:
                # A stated choice is not a mere wish, and anything else is not a choice.
                blocked = "user_intent" if explicit_choice(quote) else "user_decision"
                allowed = [kind for kind in kinds if kind != blocked]
        groups.setdefault(tuple(allowed), []).append(quote)
    return groups


def salient_passages(segment):
    """Passages with instructions, limits, choices, advice or measurements."""
    return [(slot, quote) for slot, atom in enumerate(segment.spans) for quote in passages(atom.text) if salient(quote)]


def segment_schema(segment):
    schema = copy.deepcopy(SCHEMA)
    candidates = schema["properties"]["candidates"]
    claims = candidates["items"]["properties"]["claims"]
    fields = claims["items"]["properties"]
    evidence = fields["evidence"]
    slots = {}
    for slot, atom in enumerate(segment.spans):
        for kinds, quotes in _groups(atom).items():
            slots.setdefault(kinds, []).append({
                "type": "object", "additionalProperties": False, "required": ["slot", "quote"],
                "properties": {"slot": {"const": slot}, "quote": {"enum": quotes}},
            })
    # Evidence comes first, so the claim is written after its source is chosen.
    branches = [{
        "type": "object", "additionalProperties": False,
        "required": ["evidence", "kind", "text", "confidence"],
        "properties": {
            "evidence": {**evidence, "items": {"anyOf": options}},
            "kind": {"enum": list(kinds)}, "text": fields["text"], "confidence": fields["confidence"],
        },
    } for kinds, options in slots.items()]
    important = len(salient_passages(segment))
    if important:
        # The model otherwise drops instructions and advice, or declines the whole chunk.
        fewest = min(2, -(-important // claims["maxItems"]))
        candidates["minItems"] = fewest
        candidates["maxItems"] = min(candidates["maxItems"], max(fewest, -(-important // 3)))
        claims["minItems"] = min(3, important // fewest)
    if not any("user_decision" in kinds for kinds in slots):
        kind = candidates["items"]["properties"]["type"]
        kind["enum"] = [value for value in kind["enum"] if value != "decision"]
    if branches:
        claims["items"] = {"anyOf": branches}
    else:
        candidates["maxItems"] = 0
    return schema


def schema_hash(schema):
    # Constrained decoding follows property order, so preserve it.
    return hashlib.sha256(json.dumps(schema, separators=(",", ":")).encode("utf-8")).hexdigest()
