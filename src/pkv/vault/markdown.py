import html
import json
import posixpath
import re
import unicodedata
from datetime import date, datetime
from urllib.parse import quote, unquote

import yaml

from ..errors import PKVError

PREFIXES = {
    "project": ("prj", "02-Projects"),
    "idea": ("idea", "03-Ideas"),
    "concept": ("con", "04-Concepts"),
    "research": ("res", "05-Research"),
    "decision": ("dec", "06-Decisions"),
    "question": ("q", "07-Questions"),
    "requirement": ("req", "08-Requirements"),
    "source": ("src", "10-Sources"),
    "topic": ("top", "00-Topics"),
    "summary": ("sum", "01-Summaries"),
    "book": ("bok", "12-Books"),
}
SENSITIVITIES = {"private", "restricted", "shareable"}
GENERIC = {"proposed", "accepted", "rejected", "superseded", "draft", "unknown"}
STATUSES = {
    "project": {"planning", "active", "paused", "completed", "abandoned", "unknown"},
    "question": {"open", "resolved"},
    "source": {"archived"},
    "topic": {"generated"},
    "summary": {"generated"},
    "book": {"generated"},
}
ID_PATTERN = re.compile(
    r"(?:prj|idea|con|res|dec|q|req|src|top|sum|bok)_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
)
LINK_PATTERN = re.compile(r"(?<!!)\\?\[[^\n]*?(?<!\\)\]\(([^)\s]+)\)")
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")
ORIGINS = {"shared-intake", "private-intake", "archive"}
SECRET = re.compile(
    r"\b(?:sk-(?:ant-|proj-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|"
    r"github_pat_[A-Za-z0-9_]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16}|"
    r"xox[baprs]-[A-Za-z0-9-]{12,})\b|"
    r"(?i:\b(?:api[_ -]?key|access[_ -]?token|secret[_ -]?key|password)\s*[:=]\s*)"
    r"""["']?[A-Za-z0-9+/=_-]{12,}"""
)


class _PropertyLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise yaml.YAMLError("aliases are outside the vault schema")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        pairs = self.construct_pairs(node, deep=deep)
        values = {}
        for key, value in pairs:
            if not isinstance(key, str) or key in values:
                raise yaml.YAMLError("invalid or duplicate property")
            values[key] = value
        return values


def safe_display(value):
    value = EMAIL.sub("[email removed]", SECRET.sub("[redacted]", value))
    return " ".join(value.split())[:240]


def escaped(value):
    cleaned = html.escape(safe_display(value), quote=False)
    return re.sub(r"([\\\[\]()*_#\x60!|])", r"\\\1", cleaned)


def slug(title):
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", ascii_title.casefold())[:60].strip("-") or "note"


# Obsidian leaves the codes for these characters undecoded, so they must appear as themselves.
LINK_SAFE = "/-._~,;@&=+$"


def link(label, parent, target):
    relative = posixpath.relpath(target, posixpath.dirname(parent) or ".")
    return f"[{escaped(label)}]({quote(relative, safe=LINK_SAFE)})"


_BAD_NAME = re.compile(r'[<>:"/\\|?*#^\[\]\x00-\x1f]+')
_RESERVED = {"con", "prn", "aux", "nul", *(f"{name}{number}" for name in ("com", "lpt") for number in range(1, 10))}
_NOTE_LINK = re.compile(r"(?<!!)\[((?:\\.|[^\]\\\n])*)\]\(([^)\s]*)\)")


def file_title(title):
    """A readable file name that is safe on Windows."""
    name = " ".join(_BAD_NAME.sub(" ", unicodedata.normalize("NFC", title)).split())[:60].strip(" .")
    return name + " note" if name.casefold() in _RESERVED else name or "Untitled"


def to_paths(body, path, paths):
    """Turn [label](note ID) into relative links. Returns the text and any targets that are not notes."""
    unknown = []
    known = set(paths.values())

    def replace(match):
        target = match[2]
        if target in paths:
            return f"[{match[1]}]({quote(posixpath.relpath(paths[target], posixpath.dirname(path)), safe=LINK_SAFE)})"
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(target)))
        if resolved not in known:
            unknown.append(target)
        return match[0]

    return _NOTE_LINK.sub(replace, body), unknown


def to_ids(body, path, identities):
    """Turn relative links back into note IDs, the form that AI tools read and write."""
    def replace(match):
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(match[2])))
        return f"[{match[1]}]({identities[resolved]})" if resolved in identities else match[0]

    return _NOTE_LINK.sub(replace, body)


def frontmatter(properties):
    lines = ["---"]
    for name, value in properties.items():
        # Obsidian removes the quotes around dates when the owner edits a page's properties.
        lines.append(f"{name}: {json.dumps(value, ensure_ascii=False, default=str)}")
    return "\n".join([*lines, "---", ""])


def note_text(properties, body):
    return frontmatter(properties) + "\n" + body


def _date(value):
    if value is None:
        return True
    if isinstance(value, datetime):
        return value.tzinfo is not None
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def parse_note(text):
    lines = text.splitlines(keepends=True)
    try:
        if not lines or lines[0].strip() != "---":
            raise ValueError
        stop = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
        raw = "".join(lines[1:stop])
        if len(raw) > 32768:
            raise ValueError
        props = yaml.load(raw, Loader=_PropertyLoader)
        if not isinstance(props, dict):
            raise ValueError
        props = {name: value.isoformat() if isinstance(value, date) else value for name, value in props.items()}
        note_kind = props["type"]
        identity = props["id"]
        if (
            type(props["schema_version"]) is not int or props["schema_version"] != 1
            or note_kind not in PREFIXES or not ID_PATTERN.fullmatch(identity)
            or not identity.startswith(PREFIXES[note_kind][0] + "_")
            or not isinstance(props["title"], str) or not props["title"].strip()
            or props["status"] not in STATUSES.get(note_kind, GENERIC)
            or props["sensitivity"] not in SENSITIVITIES
            or ("origin" in props and props["origin"] not in ORIGINS)
            or type(props.get("hidden_from_cloud", False)) is not bool
            or type(props["revision"]) is not int or props["revision"] < 1
            or not _date(props["created_at"]) or not _date(props["updated_at"])
        ):
            raise ValueError
        for field in ("aliases", "tags", "sources"):
            array = props.get(field, [])
            if not isinstance(array, list) or len(array) > (5000 if field == "sources" else 100) or any(
                not isinstance(item, str) or len(item) > 240 for item in array
            ):
                raise ValueError
        return props, "".join(lines[stop + 1:])
    except (KeyError, TypeError, ValueError, StopIteration, RecursionError, yaml.YAMLError) as exc:
        raise PKVError("INVALID_INPUT", "A vault note has invalid or unsafe properties.") from exc
