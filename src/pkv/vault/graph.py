"""Color the Obsidian graph by kind of note, keeping the owner's other graph settings."""
import re

from ..errors import PKVError
from ..ingest.storage import atomic_json, read_json
from ..vault_archive import FOLDER
from .markdown import PREFIXES

COLORS = {
    "topic": 0xF5A623, "project": 0xE5484D, "idea": 0xF7D154, "concept": 0x4C9BE8, "research": 0x2BB6A8,
    "decision": 0x46A758, "question": 0xB675E0, "requirement": 0xE879B9, "summary": 0x8B98A5, "book": 0xC08552,
}
HIDDEN = ("09-Indexes", "10-Sources", "11-Inbox", "99-System")
# The whole path is matched, because file:AGENTS also hides every note with "agents" in its name.
_ROOT_FILES = r"-path:/^(INDEX|AGENTS)\.md$/"
_OURS = re.compile(r'path:"?\d\d-[A-Z][a-z]+"?')
_FILTER = re.compile(r'\s*-(?:path:"?\d\d-[A-Z][a-z]+"?|file:(?:INDEX|AGENTS)|path:/\^\(INDEX\|AGENTS\)\\\.md\$/)(?=\s|$)')


def color_graph(vault):
    path = vault.path(".obsidian/graph.json")
    current = read_json(path) if path.is_file() else {}
    if not isinstance(current, dict) or not isinstance(current.get("colorGroups", []), list):
        raise PKVError("CONFLICT", "Obsidian's graph settings have an unknown shape, so they were left alone.")
    own = [
        group for group in current.get("colorGroups", [])
        if not (isinstance(group, dict) and _OURS.fullmatch(str(group.get("query", ""))))
    ]
    groups = [{"query": f'path:"{PREFIXES[kind][1]}"', "color": {"a": 1, "rgb": rgb}} for kind, rgb in COLORS.items()]
    groups.append({"query": f'path:"{FOLDER}"', "color": {"a": 1, "rgb": 0x5C6670}})
    search = _FILTER.sub("", " " + str(current.get("search", ""))).strip()
    hidden = " ".join([*(f'-path:"{name}"' for name in HIDDEN), _ROOT_FILES])
    wanted = {
        **current, "search": f"{search} {hidden}".strip(), "collapse-filter": False, "collapse-color-groups": False,
        "showAttachments": True,  # Books in the archive folder are attachments to Obsidian.
        # The first matching group sets the color, so the owner's groups win.
        "colorGroups": [*own, *groups],
    }
    if wanted != current:
        atomic_json(path, wanted)
    return {"groups": len(groups), "your_groups_kept": len(own), "changed": wanted != current}
