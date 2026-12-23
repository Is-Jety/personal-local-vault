import io
import json
import re

from ..encoding import decode_json
from ..errors import PKVError

_NONSPACE = re.compile(r"[^ \t\r\n]")
_READ_CHARS = 64 * 1024


class _Reader:
    def __init__(self, handle, limit):
        self.text = io.TextIOWrapper(handle, encoding="utf-8-sig", newline="")
        self.limit = limit
        self.buffer = ""
        self.index = 0
        self.eof = False

    def fill(self, size=_READ_CHARS):
        suffix = self.text.read(size)
        self.eof = not suffix
        self.buffer = self.buffer[self.index:] + suffix
        self.index = 0

    def trim(self):
        while True:
            match = _NONSPACE.search(self.buffer, self.index)
            if match:
                self.index = match.start()
                return self.buffer[self.index]
            self.index = len(self.buffer)
            if self.eof:
                return ""
            self.fill()

    def value(self):
        while True:
            try:
                _, end = json.JSONDecoder().raw_decode(self.buffer, self.index)
                partial_number = (
                    end < len(self.buffer) and self.buffer[self.index] in "-0123456789"
                    and re.fullmatch(r"[.eE][+0-9-]*", self.buffer[end:]) is not None
                )
                if (end < len(self.buffer) and not partial_number) or self.eof:
                    break
            except json.JSONDecodeError:
                if self.eof:
                    raise
            available = len(self.buffer) - self.index
            room = self.limit + _READ_CHARS - available
            if room <= 0:
                raise PKVError("BUDGET_EXCEEDED", "JSON record exceeds the configured record limit.")
            self.fill(min(room, max(_READ_CHARS, available)))
        raw = self.buffer[self.index:end]
        if len(raw.encode("utf-8")) > self.limit:
            raise PKVError("BUDGET_EXCEEDED", "JSON record exceeds the configured record limit.")
        self.index = end
        return decode_json(raw)


def iter_json(handle, limit):
    """Yield top-level array items incrementally; other roots are one bounded value."""
    reader = _Reader(handle, limit)
    try:
        if reader.trim() != "[":
            value = reader.value()
            if reader.trim():
                raise ValueError("trailing JSON data")
            yield "", value
            return

        reader.index += 1
        index = 0
        if reader.trim() != "]":
            while True:
                value = reader.value()
                delimiter = reader.trim()
                if delimiter not in (",", "]"):
                    raise ValueError("missing JSON array delimiter")
                yield f"/{index}", value
                index += 1
                if delimiter == "]":
                    break
                reader.index += 1
                reader.trim()
        reader.index += 1
        if reader.trim():
            raise ValueError("trailing JSON data")
    finally:
        reader.text.detach()


def iter_jsonl(handle, limit):
    offset = 0
    while raw := handle.readline(limit + 1):
        start = offset
        offset += len(raw)
        if len(raw) > limit:
            while raw and not raw.endswith(b"\n"):
                raw = handle.readline(limit + 1)
                offset += len(raw)
            yield (start, offset), None, "JSONL record exceeds the configured record limit."
            continue
        if start == 0:
            raw = raw.removeprefix(b"\xef\xbb\xbf")
        if not raw.strip():
            continue
        try:
            value = decode_json(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            yield (start, offset), None, "Malformed UTF-8 or JSON in JSONL record."
        else:
            yield (start, offset), value, None
