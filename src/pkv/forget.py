"""Delete a private original for good, when the owner asks for it by name."""
import shutil

from . import private_files
from .errors import PKVError
from .index.search import refresh
from .ingest.storage import read_json
from .vault.service import Vault

ACCOUNT = "private-intake"


def forget(config, name, *, confirmed=False):
    """Find private originals by file name. Delete the one that matches, with its copies, its card and its records."""
    vault = Vault(config)
    found = vault.archive.named(name, ACCOUNT)
    rows = [{"batch": manifest["batch_id"], "imported_at": manifest["imported_at"], "bytes": manifest["byte_size"]} for manifest in found]
    if not found:
        raise PKVError("NOT_FOUND", "No private original has that file name.")
    if len(found) > 1:
        raise PKVError("CONFLICT", f"{len(found)} private originals have that name, so nothing was deleted.")
    if not confirmed:
        return {"found": rows, "deleted": False, "next": "Add --yes to delete it. This cannot be undone."}
    manifest, = found
    records = [vault.archive.source(row["source_id"], row["revision_id"]) for row in manifest["records"] if "revision_id" in row]
    latest = vault.archive.latest_sources()
    # A card on which a note is built refuses to go, so this comes first.
    for record in records:
        if latest[record["source_id"]]["batch_id"] == manifest["batch_id"]:
            vault.remove_source(record["source_id"])
            shutil.rmtree(vault.operations / "history" / record["source_id"], ignore_errors=True)
    for record in records:
        vault.originals.forget(record)
    private_files.drop(config, manifest["batch_id"])
    vault.archive.delete(manifest["batch_id"])
    gone = {record["source_id"] for record in records}
    for path in (config.root / "operations" / "cleaning").glob("*.json"):
        if read_json(path).get("source_id") in gone:
            path.unlink()
    refresh(vault)
    return {"found": rows, "deleted": True}
