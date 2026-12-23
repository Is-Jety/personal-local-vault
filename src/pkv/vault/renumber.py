"""Move a vault from the first folder numbering to the current one, keeping every link."""
import posixpath
import re
import shutil
from urllib.parse import quote, unquote

from ..config import ensure_plain_path
from ..encoding import canonical, decode_json, utc_now
from ..errors import PKVError
from ..index.search import refresh
from ..ingest.storage import atomic_bytes, atomic_json, read_json, writer_lock
from .markdown import LINK_SAFE
from .service import Vault

FOLDERS = {
    "Topics": "00-Topics", "Summaries": "01-Summaries", "01-Projects": "02-Projects", "02-Ideas": "03-Ideas",
    "03-Concepts": "04-Concepts", "04-Research": "05-Research", "05-Decisions": "06-Decisions", "06-Questions": "07-Questions",
    "07-Requirements": "08-Requirements", "08-Indexes": "09-Indexes", "09-Sources": "10-Sources", "10-Inbox": "11-Inbox",
    "00-System": "99-System",
}
_RETIRED = "11-Archive"
_LINK = re.compile(r"(\]\()([^)\s]+)(\))")
_WIKI = re.compile(r"(\[\[)([^\]\n|#]+)")


def _moved(path):
    first, slash, rest = path.partition("/")
    return FOLDERS.get(first, first) + slash + rest


def _rewrite(text, old, files):
    """Point relative links in one page at the new places."""
    new_folder = posixpath.dirname(_moved(old)) or "."

    def markdown(match):
        target, mark, anchor = match[2].partition("#")
        if not target or ":" in target:
            return match[0]
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(old), unquote(target)))
        if resolved not in files:
            return match[0]
        return match[1] + quote(posixpath.relpath(_moved(resolved), new_folder), safe=LINK_SAFE) + mark + anchor + match[3]

    return _WIKI.sub(lambda match: match[1] + _moved(match[2]), _LINK.sub(markdown, text))


def renumber(config):
    vault = Vault(config, old_folders=True)
    present = [name for name in FOLDERS if vault.path(name).is_dir()]
    if not present:
        return {"changed": False}
    if any(vault.path(FOLDERS[name]).exists() for name in present):
        raise PKVError("CONFLICT", "The vault has folders from both numberings. Nothing was moved.")
    with writer_lock(vault.lock):
        if vault.plan_path.exists():
            raise PKVError("CONFLICT", "An earlier vault update did not finish. Run reindex first.")
        state = read_json(vault.state_path) if vault.state_path.is_file() else {}
        files = {}
        for path in sorted(vault.root.rglob("*")):
            relative = path.relative_to(vault.root).as_posix()
            if path.is_file() and not relative.startswith(".obsidian/"):
                ensure_plain_path(path)
                files[relative] = path.read_bytes()
        source_root = "09-Sources/"
        for path, expected in state.items():
            data = files.get(path)
            if data is not None and path.startswith(source_root):
                data = data.split(b"\n## Owner notes\n", 1)[0]
            if data is None or vault._managed_hash(data, "") != expected:
                raise PKVError("CONFLICT", "A generated vault page was edited. Run reindex before moving folders.")
        # Work out every changed file before anything moves.
        changed = {}
        for path, data in files.items():
            if path.endswith(".md"):
                result = _rewrite(data.decode("utf-8"), path, files).encode("utf-8")
            elif path.startswith("00-System/Registry/") and path.endswith(".json"):
                record = decode_json(data.decode("utf-8"))
                result = canonical({**record, "path": _moved(record["path"])}) + b"\n"
            else:
                continue
            if result != data:
                changed[path] = result
        backup = config.root / "backups" / ("vault-before-renumbering-" + re.sub(r"\D", "", utc_now())[:14])
        shutil.copytree(vault.root, backup)
        done = []
        try:
            for name in present:
                vault.path(name).rename(vault.path(FOLDERS[name]))
                done.append(name)
        except OSError as exc:
            for name in reversed(done):
                vault.path(FOLDERS[name]).rename(vault.path(name))
            raise PKVError("CONFLICT", "Another program is using a vault folder. Nothing was moved. Close it and try again.") from exc
        for path, data in changed.items():
            atomic_bytes(vault.path(_moved(path)), data)
        atomic_json(vault.state_path, {
            _moved(path): vault._managed_hash(changed.get(path, files[path]), _moved(path)) for path in state
        })
        retired = vault.path(_RETIRED)
        if retired.is_dir() and not any(retired.iterdir()):
            retired.rmdir()
        atomic_json(vault.operations / "vault-search-dirty.json", {"schema_version": 1})
    refresh(Vault(config))
    return {"changed": True, "folders": len(done), "files_updated": len(changed), "backup": backup.name}
