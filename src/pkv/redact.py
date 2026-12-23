"""Remove sensitive details before text can reach the vault.

These fixed rules always run. Private Intake adds a pass by a local model in
redact_local.py. Neither is perfect, so private drafts still need owner review.
"""
import re
from collections import Counter

from .vault.markdown import EMAIL, SECRET

_CARD = re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-])")
_RULES = (
    ("private key", re.compile(
        r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----.*?(?:-----END [A-Z ]{0,40}PRIVATE KEY-----|\Z)", re.S)),
    ("login", re.compile(r"(?<=://)[^\s/@:]{1,200}:[^\s/@]{1,200}(?=@)")),
    ("email", EMAIL),
    ("link signature", re.compile(r"(?i)(?<=[?&])(?:x-amz-[\w-]+|sig(?:nature)?|token|access_token|hm)=[^\s&\"'<>)\]]{8,}")),
    ("token", re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?|\b(?i:bearer)\s+[\w.~+/=-]{16,}")),
    ("key", re.compile(
        r"\b(?:sk|pk|rk)_(?:live|test)_\w{10,}|\bAIza[\w-]{30,}|\bhf_[A-Za-z0-9]{20,}|\bglpat-[\w-]{16,}")),
    ("secret", SECRET),
    ("password", re.compile(
        r"(?i)\b(?:pass(?:word|code|phrase)|pass(?=[\"'*\x60 ]{0,4}[:=][\"'*\x60 ]{0,4}(?=[^\s|]*[A-Za-z])(?=[^\s|]*\d))|pwd|pin(?: code| number)?|secret|(?:api|access|secret|private)[ _-]?key|"
        r"(?:access|auth|refresh)[ _-]?token|client[ _-]?secret|recovery code)\b"
        r"(?:[\"'*\x60 ]{0,4}(?:[:=]|\bis\b)[\"'*\x60 ]{0,4})(?!\[)(?=\S{4})"
        r"(?!(?:not|the|a|an|to|in|on|that|this|very|too|now|required|needed|missing|empty|none|null|true|false|wrong|"
        r"still|being|used|stored|expired|invalid)\b)[^\s\"'\x60]{4,200}")),
    ("username", re.compile(
        r"(?i)(?:\b(?:user ?name|user ?id|login(?: name| id)?)\b[\"'*\x60 ]{0,4}(?:[:=]|\bis\b)[\"'*\x60 ]{0,4}|\busername +)"
        r"(?!\[)(?!(?:and|or|not|the|a|an|to|in|on|for|field|that|this|required|needed|missing|empty|none|null|true|false|"
        r"broken|slow|down|working|still|being|used|removed|stored|expired|invalid|is|was|must|should|can|has)\b)[^\s\"'\x60,;]{3,100}")),
    ("account number", re.compile(
        r"(?i)\b(?:sort code|routing(?: number| no\.?)?|(?:account|acct)(?: number| no\.?)|acct\.?|iban)\b"
        r"[ :=#]{0,3}(?:is )?(?!\[)(?=[A-Z0-9 -]{0,12}\d)[A-Z0-9](?:[A-Z0-9-]|(?<=\d) (?=\d)){4,33}")),
    ("government ID", re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])")),
    ("phone", re.compile(
        r"(?<![\w.-])(?:\+\d{1,3}[ .-]?(?:\(\d{1,4}\)[ .-]?)?\d{2,4}(?:[ .-]?\d{2,4}){1,4}|"
        r"\(\d{3}\) ?\d{3}[ .-]?\d{4}|\d{3}[ .-]\d{3}[ .-]\d{4})(?![\w-])")),
)


def _luhn(value):
    digits = [int(char) for char in value if char.isdigit()]
    total = sum(digits[-1::-2]) + sum(sum(divmod(2 * digit, 10)) for digit in digits[-2::-2])
    return total % 10 == 0


def redact(text):
    """Apply the fixed rules. Returns the cleaned text and a count for each kind."""
    counts = Counter()

    def card(match):
        if not _luhn(match[0]):
            return match[0]
        counts["card number"] += 1
        return "[card number removed]"

    text = _CARD.sub(card, text)
    for kind, pattern in _RULES:
        text, found = pattern.subn(f"[{kind} removed]", text)
        if found:
            counts[kind] += found
    return text, counts
