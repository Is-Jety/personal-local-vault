import hashlib
import json
from datetime import datetime, timezone


def canonical(value) -> bytes:
    """Version 1: sorted Python JSON keys, UTF-8, no whitespace or nonfinite numbers."""
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_):
    raise ValueError("nonfinite JSON number")


def decode_json(text):
    value = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    canonical(value)  # Reject escaped unpaired surrogates and numeric overflow.
    return value


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def pointer_token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")
