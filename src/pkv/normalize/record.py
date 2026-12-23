import re
import uuid
from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser

from ..encoding import canonical, digest
from .topology import array_topology, chatgpt_tree, invalid

# Application-owned namespace for schema v1. Never change in place.
NAMESPACE = uuid.UUID("e93439ae-5143-4765-96c9-8166c0cd476a")
ROLES = {"user", "assistant", "system", "tool"}
REF_TYPES = {
    "image": "image_reference", "image_asset_pointer": "image_reference",
    "audio": "audio_reference", "audio_asset_pointer": "audio_reference",
    "file": "file_reference", "document": "file_reference", "artifact": "file_reference",
}
TOOL_TYPES = {"tool_use", "tool_result", "tool_call", "function_call", "tool_output"}


def stable_id(prefix, *values):
    return prefix + "_" + str(uuid.uuid5(NAMESPACE, canonical(values).decode("utf-8")))


def _string(value):
    return value if isinstance(value, str) else None


def _id(row, *keys):
    for key in keys:
        if row.get(key) is not None:
            value = row[key]
            if not isinstance(value, str) or not value.strip():
                invalid("A native ID is not a nonempty string.")
            return value
    return None


def _raw_datetime(value):
    try:
        if type(value) in (int, float):
            date = datetime.fromtimestamp(value, timezone.utc)
        elif isinstance(value, str) and "T" in value:
            date = datetime.fromisoformat(value)
        else:
            return None
        if date.tzinfo is not None:
            return date.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except (OSError, OverflowError, ValueError):
        pass
    return None


class _InertHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "template"):
            self.hidden += 1
        if not self.hidden and tag in ("p", "br", "div", "li", "pre"):
            self.text.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag in ("script", "style", "template"):
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def _metadata(data, keys):
    return {key: data[key] for key in keys if key in data and isinstance(data[key], (str, int, bool))}


def _part(value, preferred="text"):
    if isinstance(value, str):
        return {"type": preferred, "text": value}
    if not isinstance(value, dict):
        return {"type": "unknown", "content_sha256": digest(value)}
    native = value.get("type", value.get("content_type", preferred))
    native = native if isinstance(native, str) else "unknown"
    text = value.get("text")
    if native in ("text", "code", "input_text", "output_text") and isinstance(text, str):
        part = {"type": "code" if native == "code" else preferred, "text": text}
        part.update(_metadata(value, ("language",)))
    elif native in REF_TYPES:
        part = {"type": REF_TYPES[native]}
        part.update(_metadata(value, ("id", "name", "file_name", "path", "entry", "asset_pointer", "mime_type")))
    elif native in TOOL_TYPES:
        part = {"type": "tool_data"}
        if len(canonical(value)) <= 64 * 1024:
            part["data"] = value
    else:
        part = {"type": "unknown"}
    part.update(native_type=native, content_sha256=digest(value))
    for key in ("citations", "references"):
        if key in value:
            part[key] = value[key]
    return part


def _parts(message, chatgpt):
    content = message.get("content")
    if chatgpt and isinstance(content, dict):
        kind = content.get("content_type")
        if isinstance(content.get("parts"), list) and kind in ("text", "code", "multimodal_text"):
            preferred = "code" if kind == "code" else "text"
            parts = [_part(value, preferred) for value in content["parts"]]
        else:
            parts = [_part(content)]
    elif isinstance(content, list):
        parts = [_part(value) for value in content]
        if not parts and isinstance(message.get("text"), str):
            parts = [_part(message["text"])]
    elif content is not None:
        parts = [_part(content)]
    else:
        parts = [_part(message["text"])] if isinstance(message.get("text"), str) else []
    return parts


def _locator(base, suffix=""):
    locator = dict(base)
    if "json_pointer" in locator or suffix:
        locator["json_pointer"] = locator.get("json_pointer", "") + suffix
    return locator


def _attachments(message, parts, available, provider, locator):
    metadata = message.get("metadata")
    fields = ("attachments", "files", "artifacts")
    explicit = [
        value
        for container in (message, metadata)
        if isinstance(container, dict)
        for field in fields
        if isinstance(container.get(field), list)
        for value in container[field]
    ]
    known = {}
    for value in explicit:
        data = value if isinstance(value, dict) else {}
        attrs = _metadata(data, ("id", "file_id", "name", "file_name", "path", "entry", "size", "mime_type"))
        entry = data.get("entry", data.get("path"))
        entry_hash = available.get(entry) if isinstance(entry, str) else None
        state = "available" if entry_hash else ("missing" if provider == "claude" or entry else "unknown")
        item = {"availability": state, "metadata_sha256": digest(value), "raw_locator": locator, **attrs}
        if entry_hash:
            item["entry_sha256"] = entry_hash
        ref = str(attrs.get("id", attrs.get("file_id", item["metadata_sha256"])))
        known[ref] = item
    for part in parts:
        if part["type"] not in REF_TYPES.values():
            continue
        ref = part.get("id", part.get("asset_pointer", part.get("content_sha256")))
        if isinstance(ref, str):
            ref = ref.removeprefix("file-service://")
        if ref not in known:
            entry = part.get("entry", part.get("path"))
            entry_hash = available.get(entry) if isinstance(entry, str) else None
            item = {
                **_metadata(part, ("id", "name", "file_name", "path", "entry", "asset_pointer", "mime_type")),
                "availability": "available" if entry_hash else ("missing" if entry else "unknown"),
                "metadata_sha256": part["content_sha256"], "raw_locator": locator,
            }
            if entry_hash:
                item["entry_sha256"] = entry_hash
            known[ref] = item
    return list(known.values())


def semantic_hash(record):
    semantic = {key: value for key, value in record.items() if key not in (
        "imported_at", "revision_id", "raw_locator", "messages", "attachments",
    )}
    semantic["messages"] = [
        {key: value for key, value in message.items() if key != "raw_locator"}
        for message in record["messages"]
    ]
    semantic["attachments"] = [
        {key: value for key, value in entry.items() if key != "raw_locator"}
        for entry in record["attachments"]
    ]
    return "rev_" + digest(semantic)


def normalize(candidate, *, provider, account, batch_id, imported_at, origin, registry, available, metadata=None):
    kind, data = candidate.kind, candidate.value
    supplied_hash = digest(data) if metadata is None else digest([data, metadata])
    locator = {**candidate.locator, "batch_id": batch_id}
    topology, active, warnings, topology_known = [], None, [], True
    if kind in ("manual-text-v1", "html-text-v1"):
        row = metadata or {}
        if kind == "html-text-v1":
            parser = _InertHTML()
            parser.feed(data)
            parser.close()
            data = "".join(parser.text)
        rows = [("0", {"text": data}, [], "")]
    elif kind == "chatgpt-mapping-v1":
        row = data
        rows, topology, active, warnings = chatgpt_tree(row)
    else:
        row = data
        field = "chat_messages" if kind == "claude-chat-messages-v1" else "messages"
        rows, keys, topology_known = array_topology(row[field], field)
        if row.get("active_leaf_id") is not None:
            target = row["active_leaf_id"]
            if not isinstance(target, str) or target not in keys:
                invalid("Active message is absent from the supplied messages.")
            active = keys[target]
    native_id = _id(row, "uuid", "id", "conversation_id") if provider == "claude" else _id(
        row, "id", "conversation_id", "uuid"
    )
    source = (
        stable_id("src", provider, account, native_id) if native_id is not None
        else registry("src", [provider, account, "origin-v1", origin])
    )
    if native_id is None:
        warnings.append("Native conversation ID unavailable; changed anonymous copies require manual matching.")
    if not topology_known:
        warnings.append("Message order is supplied; parent relationships were not supplied.")
    if not rows:
        warnings.append("Conversation contains no accessible messages.")

    ids, native_ids, native_seen, parent_counts = {}, {}, set(), Counter()
    for ordinal, (key, message, parent_keys, _) in enumerate(rows):
        native = _id(message, "id", "uuid", "message_id")
        if native is not None and native in native_seen:
            invalid("Conversation contains a duplicate native message ID.")
        if native is not None:
            native_seen.add(native)
        ids[key] = (
            stable_id("msg", source, native) if native is not None
            else registry("msg", [source, "occurrence-v1", ordinal, parent_keys, digest(message)])
        )
        native_ids[key] = native
        parent_counts.update(parent_keys)
    if active is not None and parent_counts[active]:
        if kind == "chatgpt-mapping-v1":
            raise AssertionError("mapping leaf is not a message leaf")
        warnings.append("Supplied active message has descendants.")
        active = None

    messages, attachments = [], []
    for ordinal, (key, message, parent_keys, pointer) in enumerate(rows):
        author = message.get("author")
        role = _string(author.get("role")) if isinstance(author, dict) else None
        role = role or _string(message.get("sender")) or _string(message.get("role"))
        normalized_role = "user" if role == "human" else role if role in ROLES else "unknown"
        created = message.get("create_time", message.get("created_at"))
        message_locator = _locator(locator, pointer)
        parts = _parts(message, kind == "chatgpt-mapping-v1")
        result = {
            "message_id": ids[key], "native_message_id": native_ids[key],
            "parent_ids": [ids[parent] for parent in parent_keys], "ordinal": ordinal,
            "role": normalized_role, "native_role": role, "created_at": _raw_datetime(created),
            "original_created_at": created, "parts": parts, "raw_locator": message_locator,
            "content_sha256": digest(parts),
        }
        raw_metadata = message.get("metadata")
        for obj in (message, raw_metadata):
            if isinstance(obj, dict):
                for field in ("citations", "content_references"):
                    if field in obj:
                        result[field] = obj[field]
        messages.append(result)
        attachments.extend(_attachments(message, parts, available, provider, message_locator))

    for node in topology:
        node["message_id"] = ids.get(node.pop("message_key"))
    attachments.extend(_attachments(row, [], available, provider, locator))
    created = row.get("create_time", row.get("created_at"))
    updated = row.get("update_time", row.get("updated_at"))
    record = {
        "schema_version": 1, "source_id": source, "provider": provider, "account_alias": account,
        "native_conversation_id": native_id, "title": _string(row.get("title", row.get("name"))),
        "created_at": _raw_datetime(created), "updated_at": _raw_datetime(updated),
        "original_created_at": created, "original_updated_at": updated, "imported_at": imported_at,
        "completeness": "partial" if provider in ("generic", "deepseek") else "unknown",
        "collection_method": row.get("collection_method", "manual" if kind.endswith("text-v1") else "supplied_export"),
        "active_leaf_id": ids.get(active), "messages": messages, "attachments": attachments,
        "topology": topology, "topology_known": topology_known,
        "native_current_node": row.get("current_node"), "source_metadata_sha256": supplied_hash,
        "raw_locator": locator, "warnings": warnings,
    }
    record["revision_id"] = semantic_hash(record)
    statistics = {
        "messages": len(messages), "branches": (
            sum(len(node["child_node_ids"]) > 1 for node in topology)
            if topology else sum(count > 1 for count in parent_counts.values())
        ),
        "attachments": dict(Counter(item["availability"] for item in attachments)),
    }
    return record, statistics


SOURCE_ID = re.compile(r"src_[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
MESSAGE_ID = re.compile(r"msg_[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}")
REVISION_ID = re.compile(r"rev_[a-f0-9]{64}")
