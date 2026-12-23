"""Numbered passages, and the fixed checks on every generated paragraph."""
import re
from collections import Counter
from dataclasses import dataclass, replace

from ..extract.cues import explicit_choice, someone_else
from ..redact import redact

PASSAGE_CHARS = 500
# Plain documents have no speaker, so their text is never treated as the owner's own statement.
SPEAKERS = {"user": ("YOU", "You wrote"), "assistant": ("AI", "The AI wrote"), "unknown": ("DOCUMENT", "The document says")}
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_CLAIMED_CHOICE = re.compile(
    r"\b(?:you|user|owner)(?:['’]ve| have| had)?(?: \w+ly)? (?:decided|chose|chosen|picked|selected|rejected|settled on|ruled out|opted)\b|"
    r"\b(?:your|the user['’]s|the final) (?:decision|choice) (?:is|was)\b", re.I)
_PLAN = re.compile(r"\b(?:I|we)(?:['’]ll| will|['’]m going to| am going to|['’]re going to| are going to)\b", re.I)
_GUESS = re.compile(
    r"\b(?:likely (?:stems?|reflects?|because|due|to (?:avoid|simplify|reduce))|(?:probably|presumably|perhaps) (?:because|to (?:avoid|simplify))|"
    r"(?:suggests?|indicat\w+|implies|implying|reflect\w*) (?:a|an|that (?:you|the owner)|your|the owner['’]s) (?:desire|preference|need|wish|want\w*|prefer\w*|value\w*))\b", re.I)
_HEDGE = re.compile(r"\b(?:likely|probably|presumably|perhaps|possibly|usually|may|might|could)\b", re.I)
_ADOPTED = re.compile(
    r"\byou(?:['’]ve| have)?(?: (?:also|then|now|\w+ly))? (?:agreed|accepted|adopted|approved|confirmed|added|installed|implemented|configured|set|placed|"
    r"included|selected|decided|chose|chosen|opted|settled|limited|capped|specified)\b", re.I)
_COMMITTED = re.compile(r"\b(?:must|want|need|has to|have to|fine|good|yes|agreed|added|installed|pushed|set|bought|made|tried)\b", re.I)
_COMMON = {"about", "after", "also", "because", "been", "before", "could", "each", "from", "have", "into", "more", "only", "over", "should", "than",
           "that", "their", "them", "then", "there", "these", "they", "this", "when", "which", "while", "will", "with", "would", "your"}
_BREAK = re.compile(r"(?<=[.!?。！？])\s+|\n+")


@dataclass(frozen=True)
class Passage:
    message_id: str
    message: int
    part_index: int
    start: int
    end: int
    role: str
    text: str
    choice: bool


def passages(record):
    """Split a conversation into numbered spans, with sensitive details removed from the text."""
    found = []
    for number, message in enumerate(record["messages"], 1):
        if message["role"] not in SPEAKERS:
            continue
        for index, part in enumerate(message["parts"]):
            text = part.get("text")
            if part["type"] not in ("text", "code") or not isinstance(text, str):
                continue
            cuts, start = [], 0
            for match in _BREAK.finditer(text):
                if match.end() - start >= PASSAGE_CHARS // 2:
                    cuts.append(match.end())
                    start = match.end()
            position = 0
            for cut in [*cuts, len(text)]:
                while position < cut:
                    end = min(cut, position + 2 * PASSAGE_CHARS)
                    piece = text[position:end]
                    if piece.strip():
                        sentences = [item for item in _BREAK.split(piece) if item]
                        choice = message["role"] == "user" and any(
                            explicit_choice(item) and not someone_else(item, 0, len(item)) for item in sentences)
                        found.append(Passage(
                            message["message_id"], number, index, position, end, message["role"], piece.strip(), choice))
                    position = end
    return _cleaned(record, found)


def _cleaned(record, found):
    expected, cleaned = {}, []
    for message in record["messages"]:
        for index, part in enumerate(message["parts"]):
            if isinstance(part.get("text"), str):
                expected[message["message_id"], index] = sum(redact(part["text"])[1].values())
    removed = Counter()
    for item in found:
        text, counts = redact(item.text)
        removed[item.message_id, item.part_index] += sum(counts.values())
        cleaned.append(replace(item, text=text))
    # A detail split across two passages is missed above, so withhold that whole part.
    return [
        replace(item, text="[withheld: sensitive detail]")
        if removed[item.message_id, item.part_index] < expected[item.message_id, item.part_index] else item
        for item in cleaned
    ]


def numbers(text):
    return {value.replace(",", "").rstrip(".") for value in _NUMBER.findall(text)}


def problems(text, cited):
    """Reasons why a paragraph is not supported by its cited passages."""
    found = []
    if not cited:
        return ["no_source"]
    if numbers(text) - set().union(*(numbers(item.text) for item in cited)):
        found.append("unsupported_number")
    if _CLAIMED_CHOICE.search(text) and not any(item.choice for item in cited):
        found.append("unsupported_decision")
    return found


def soften(text, cited):
    """Describe a stated plan as a plan when the model called it a decision."""
    if any(item.role == "user" and _PLAN.search(item.text) for item in cited):
        text = re.sub(r"\b(you|owner|user)( \w+ly)? (?:decided|chose|opted) to\b", r"\1\2 planned to", text, flags=re.I)
    return text


def guesses(text, cited):
    """True when a sentence speculates and its sources do not."""
    return bool(_GUESS.search(text)) or (bool(_HEDGE.search(text)) and not any(_HEDGE.search(item.text) for item in cited))


def _terms(text):
    return {word[:5] for word in re.findall(r"\w+", text.casefold())
            if (len(word) >= 4 or any(char.isdigit() for char in word)) and word not in _COMMON}


def credit(sentence, cited):
    """Return the AI passage behind a sentence that wrongly credits its idea to the reader, if any."""
    claim = _ADOPTED.search(sentence)
    if not claim:
        return None
    words = _terms(sentence[claim.end():])
    for item in cited:
        if item.role == "user":
            for own in _BREAK.split(item.text):
                if own and (_COMMITTED.search(own) or _PLAN.search(own) or explicit_choice(own)) and words & _terms(own):
                    return None
    offered = [(len(words & _terms(item.text)), -number, item) for number, item in enumerate(cited) if item.role == "assistant"]
    best = max(offered, default=None)
    return best[2] if best and best[0] else None


def left_out(evidence, text, most=10):
    """The reader's own sentences whose figures the page never mentions."""
    known, found = numbers(text), []
    for number, item in enumerate(evidence, 1):
        if item.role == "assistant":
            continue
        for sentence in _BREAK.split(item.text):
            if sentence and numbers(sentence) - known and len(found) < most:
                known |= numbers(sentence)
                found.append((number, sentence.strip()[:300]))
    return found


def quoted(cited):
    """A truthful stand-in for a paragraph that failed its checks."""
    lines = []
    for item in cited[:3]:
        text = " ".join(item.text.split())
        text = text if len(text) <= 300 else text[:300].rsplit(" ", 1)[0] + "…"
        lines.append(SPEAKERS[item.role][1] + ": " + f"“{text}”")
    return " ".join(lines)
