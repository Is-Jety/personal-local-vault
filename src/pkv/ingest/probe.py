import zipfile
import zlib
from dataclasses import dataclass

from ..encoding import decode_json
from ..errors import PKVError
from . import anyfile, claude_code, codex, keep
from .jsondoc import iter_json, iter_jsonl

PROVIDERS = ("chatgpt", "claude", "claude-code", "codex", "deepseek", "file", "generic", "google-keep")
ADAPTER_VERSION = "1.0.0"
# Coding apps keep one chat in each file, one event on each line.
SESSIONS = {claude_code.PROVIDER: claude_code, codex.PROVIDER: codex}
DOCUMENTS = {".md", ".txt", ".html", ".htm"}
READ_ERRORS = (OSError, ValueError, RecursionError, zipfile.BadZipFile, EOFError, zlib.error)


@dataclass(frozen=True)
class Candidate:
    kind: str
    value: object
    locator: dict
    metadata: dict | None = None


def _adapter_kind(row, provider):
    if not isinstance(row, dict):
        return None
    if provider == keep.PROVIDER:
        return keep.KIND if keep.is_note(row) else None
    if len({"mapping", "chat_messages", "messages"} & row.keys()) != 1:
        return None
    if provider == "chatgpt" and isinstance(row.get("mapping"), dict):
        return "chatgpt-mapping-v1"
    if provider == "claude" and isinstance(row.get("chat_messages"), list):
        return "claude-chat-messages-v1"
    if provider in ("deepseek", "generic") and isinstance(row.get("messages"), list):
        return "generic-messages-v1"
    return None


def _claude_package_manifest(row):
    if not isinstance(row, dict) or {"chat_messages", "messages", "mapping"} & row.keys():
        return None
    files = row.get("data_files")
    total = row.get("total_files")
    if (
        not isinstance(row.get("version"), str) or not isinstance(files, list)
        or type(total) is not int or total < 0
        or any(not isinstance(item, dict) or not isinstance(item.get("filename"), str) for item in files)
    ):
        return None
    return total, len(files)


def _json_candidates(package, entry):
    with package.open(entry) as handle:
        if entry.suffix == ".jsonl":
            for span, row, issue in iter_jsonl(handle, package.limits.max_record_bytes):
                yield {"entry": entry.name, "byte_span": list(span)}, row, issue
            return
        for pointer, value in iter_json(handle, package.limits.max_record_bytes):
            if (
                pointer == "" and isinstance(value, dict)
                and isinstance(value.get("conversations"), list)
                and not {"mapping", "chat_messages", "messages"} & value.keys()
            ):
                for index, row in enumerate(value["conversations"]):
                    yield {"entry": entry.name, "json_pointer": f"/conversations/{index}"}, row, None
            else:
                yield {"entry": entry.name, "json_pointer": pointer}, value, None


def _sidecar(package, side):
    if side is None:
        return None
    if side.size > min(package.limits.max_record_bytes, 64 * 1024):
        raise ValueError("metadata sidecar exceeds its limit")
    with package.open(side) as handle:
        return decode_sidecar(handle.read(side.size + 1))


def decode_sidecar(raw):
    value = decode_json(raw.decode("utf-8-sig"))
    if not isinstance(value, dict) or not value.keys() <= {
        "id", "title", "created_at", "updated_at", "collection_method",
    } or any(not isinstance(field, str) for field in value.values()):
        raise ValueError("invalid metadata sidecar")
    return value


def scan(package, provider, visit=None, *, hashes=None, failed=None, external_metadata=None,
         commit_entry=None):
    """Probe explicit provider shapes and report every identified record and member."""
    inventory = []
    records = []
    entries = {entry.name: entry for entry in package.entries if not entry.is_dir}
    for entry in package.entries:
        start = len(records)
        item = {
            "entry": entry.name, "byte_size": entry.size, "compressed_bytes": entry.compressed_size,
            "disposition": "scanned",
        }
        inventory.append(item)
        if entry.is_dir:
            item["disposition"] = "directory"
            continue
        if failed and entry.name in failed:
            item.update(disposition="quarantined", warning="ZIP member integrity check failed.")
            continue
        if hashes is not None:
            item["sha256"] = hashes[entry.name]
        try:
            if provider == anyfile.PROVIDER:
                record = anyfile.read_file(package.path, entry.name, entry.size)
                records.append(_record({"entry": entry.name, "byte_span": [0, entry.size]}, anyfile.KIND, record, None, visit))
            elif provider in SESSIONS and entry.suffix == ".jsonl":
                reader = SESSIONS[provider]
                with package.open(entry) as handle:
                    session, bad = reader.read_session(handle, entry.name, package.limits.max_record_bytes)
                if bad:
                    item["warning"] = f"{bad} unreadable lines were left out."
                locator = {"entry": entry.name, "byte_span": [0, entry.size]}
                records.append(_record(locator, reader.KIND, session, None, visit))
            elif entry.suffix in (".json", ".jsonl") and not entry.name.endswith(".pkv.json"):
                for locator, row, issue in _json_candidates(package, entry):
                    if provider == "claude" and locator.get("json_pointer") == "" and issue is None:
                        declared = _claude_package_manifest(row)
                        if declared is not None:
                            total, listed = declared
                            item.update(disposition="export_manifest", declared_files=total, listed_files=listed)
                            if total != listed:
                                item["warning"] = "Declared file count differs from the number of manifest entries."
                            continue
                    if len(records) >= package.limits.max_records:
                        raise PKVError("BUDGET_EXCEEDED", "Package exceeds the configured record count limit.")
                    kind = _adapter_kind(row, provider) if issue is None else None
                    if issue is None and kind is None:
                        result = _record(locator, None, None, "Unsupported record shape for the selected provider.", visit)
                        result["reason_code"] = "UNSUPPORTED_FORMAT"
                    else:
                        if kind == keep.KIND:
                            row = keep.read_note(row)
                        result = _record(locator, kind, row, issue, visit)
                    records.append(result)
                if len(records) == start and item["disposition"] == "scanned":
                    item["disposition"] = "empty"
            elif entry.suffix in DOCUMENTS and provider in ("generic", "deepseek"):
                if len(records) >= package.limits.max_records:
                    raise PKVError("BUDGET_EXCEEDED", "Package exceeds the configured record count limit.")
                locator = {"entry": entry.name, "byte_span": [0, entry.size]}
                if entry.size > package.limits.max_record_bytes:
                    records.append(_record(locator, None, None, "Document exceeds the record limit.", visit))
                else:
                    with package.open(entry) as handle:
                        raw = handle.read(package.limits.max_record_bytes + 1)
                    if len(raw) != entry.size:
                        raise ValueError("document size changed")
                    kind = "html-text-v1" if entry.suffix in (".htm", ".html") else "manual-text-v1"
                    side_name = entry.name + ".pkv.json"
                    if failed and side_name in failed:
                        raise ValueError("metadata sidecar failed integrity check")
                    metadata = external_metadata if external_metadata is not None else _sidecar(
                        package, entries.get(side_name)
                    )
                    if metadata is not None and external_metadata is None:
                        locator["metadata_entry"] = side_name
                    records.append(_record(locator, kind, raw.decode("utf-8-sig"), None, visit, metadata))
            elif entry.name.endswith(".pkv.json") and provider in ("generic", "deepseek") and (
                entry.name.removesuffix(".pkv.json") in entries
                and any(entry.name.removesuffix(".pkv.json").lower().endswith(suffix) for suffix in DOCUMENTS)
            ):
                item["disposition"] = "metadata"
            else:
                item["disposition"] = "unsupported"
                item["warning"] = "Member retained in original package; no matching adapter."
        except PKVError as exc:
            if exc.code != "BUDGET_EXCEEDED":
                raise
            item.update(disposition="quarantined", warning=str(exc))
        except READ_ERRORS:
            item.update(disposition="quarantined", warning="Malformed UTF-8, JSON or ZIP member.")
        if item["disposition"] == "quarantined":
            for index in range(start, len(records)):
                records[index] = _record(
                    records[index]["locator"], None, None, "Containing member is malformed or over limit.", visit
                )
        elif commit_entry is not None:
            for index in range(start, len(records)):
                records[index] = commit_entry(records[index])
    return inventory, records


def _record(locator, kind, row, issue, visit, metadata=None):
    if issue is not None:
        return {"locator": locator, "disposition": "quarantined", "warning": issue}
    candidate = Candidate(kind, row, locator, metadata)
    if visit is None:
        if kind == "chatgpt-mapping-v1":
            messages = sum(isinstance(node, dict) and node.get("message") is not None
                           for node in row["mapping"].values())
        elif kind == "claude-chat-messages-v1":
            messages = len(row["chat_messages"])
        elif kind in ("generic-messages-v1", claude_code.KIND, codex.KIND, keep.KIND, anyfile.KIND):
            messages = len(row["messages"])
        else:
            messages = 1
        return {"locator": locator, "adapter": kind, "disposition": "recognized", "messages": messages}
    return visit(candidate)


def coverage(inventory, records):
    counts = {
        "discovered": len(records),
        "parsed": 0,
        "recognized": 0,
        "quarantined": 0,
        "duplicate": 0,
        "skipped": 0,
        "messages": 0,
        "branches": 0,
        "attachments": {"available": 0, "missing": 0, "unknown": 0},
        "members": len(inventory),
        "unsupported_members": 0,
        "quarantined_members": 0,
        "export_manifests": 0,
        "declared_files": 0,
        "listed_files": 0,
    }
    for row in records:
        counts[row["disposition"]] += 1
        for field in ("messages", "branches"):
            counts[field] += row.get(field, 0)
        for state, total in row.get("attachments", {}).items():
            counts["attachments"][state] += total
    for entry in inventory:
        if entry["disposition"] in ("unsupported", "quarantined"):
            counts[entry["disposition"] + "_members"] += 1
        elif entry["disposition"] == "export_manifest":
            counts["export_manifests"] += 1
            counts["declared_files"] += entry["declared_files"]
            counts["listed_files"] += entry["listed_files"]
    return counts
