"""Fixed wording rules that limit what the local model may claim.

They only restrict. An owner decision needs explicit choice wording, and a sentence quoted from someone else can never become the owner's view.
Only English wording is covered, so a decision stated in another language is filed as
an intent or observation until the owner reviews it.
"""
import re

_NOT_YET = re.compile(
    r"\b(?:(?:if|once|when|until|unless|before|after|whether)\b[^.!?,\n]{0,30}\b(?:decid\w*|choos\w*|chose\w*|pick\w*|settl\w*|go(?:ing)? with)|"
    r"(?:have|has|had)(?:n[o'’]?t| not| yet to| never)\b[^.!?\n]{0,20}\b(?:decid\w*|chosen|picked|settled|made up)|"
    r"(?:did|do|does|ca|can|could)(?:n['’]?t| not)\s+(?:decide|choose|pick)|no (?:final )?decision|"
    r"yet to (?:decide|choose|pick)|need to (?:decide|choose|pick)|(?:trying|struggling) to (?:decide|choose|pick))\b", re.I)
_CHOICE = re.compile(
    r"\b(?:(?:I|we)(?:['’]ve| have)?(?: just| already| finally| now)? (?:decided|chose|chosen|picked|settled on|switched to|went with|rejected)|"
    r"(?:I|we)(?:['’]m|['’]re| am| are) (?:going with|not going with|sticking with|dropping)|"
    r"(?:I|we)(?:['’]ll| will)(?: not| never)? (?:use|go with|take|keep|stick with|build|buy|add)|(?:I|we) won['’]?t (?:use|go with|take|keep|buy)|"
    r"let['’]?s (?:go with|use|include|keep|drop|skip)|(?:is|are|['’]s|['’]re) (?:out|off the table)|ruled out|final answer|final decision|my decision is)\b", re.I)
_OPEN = re.compile(
    r"\b(?:undecided|unsure|not (?:yet )?(?:sure|certain|decided)|torn between|leaning (?:to|towards?)|up in the air|on the fence|"
    r"still (?:deciding|choosing|considering|thinking|weighing|comparing|open)|thinking (?:about|of)|(?:I|we) (?:might|may)\b|maybe|perhaps|"
    r"considering|open question)\b", re.I)
_SPEECH = re.compile(
    r"(?P<who>[^\s.!?\n][^.!?\n\"“]{0,60}?)\b(?:says?|said|wrote|writes|told (?:me|us)|texted|emailed|replied|suggested|insists?|message|note|email|letter)\b"
    r"[^\"“.!?\n]{0,25}[\"“](?P<words>[^\"”\n]{8,})[\"”]", re.I)
_SELF = re.compile(r"\b(?:I|we)(?:['’]ve| have| just| already)*\s*$", re.I)
_SALIENT = re.compile(
    r"\b(?:must|never|always|need(?:s|ed)?|has to|have to|required?|limit\w*|budget|only|at (?:least|most)|no more than|do not|don['’]t|"
    r"want|would like|please|decid\w+|chose\w*|settled|undecided|torn|going with|recommend|suggest|should|could|consider|"
    r"i['’]d|keep|extend|charge|avoid)\b|\d\s?(?:°|%|[A-Za-z]{1,6}\b)", re.I)


def undecided(text):
    """True when the wording leaves a choice open."""
    if _NOT_YET.search(text):
        return True
    if _CHOICE.search(text):
        return False
    return bool(_OPEN.search(text)) or text.rstrip(" \"'”’)*_").endswith("?")


def explicit_choice(text):
    """True when the wording states a choice or rejection that has been made."""
    return bool(_CHOICE.search(text)) and not undecided(text)


def quoted_ranges(text):
    """Spans where the speaker repeats another person's words."""
    return [
        (match.start("words"), match.end("words")) for match in _SPEECH.finditer(text) if not _SELF.search(match["who"])
    ]


def someone_else(text, start, end):
    """True when little of text[start:end] is the speaker's own wording."""
    for left, right in quoted_ranges(text):
        if start < right and end > left:
            after = re.sub(r"\W+", "", text[min(right, end):end])
            if len(after) < 12:
                return True
    return False


def salient(text):
    return bool(_SALIENT.search(text))
