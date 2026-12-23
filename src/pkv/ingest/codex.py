"""Read a Codex chat file and keep what the owner and Codex said.

The archive stores the whole file. This adapter leaves out tool calls, tool
output, hidden reasoning, instruction files and text the app inserted.
"""
import json
import re
from pathlib import Path, PureWindowsPath

from ..config import ensure_plain_path
from ..encoding import decode_json
from ..errors import PKVError
from .jsondoc import iter_jsonl

KIND = "codex-session-v1"
PROVIDER = "codex"
_APP_BLOCK = re.compile(
    r"\s*(?:<(?:environment_context|user_instructions|turn_aborted|realtime_delegation|skills_instructions|permissions|"
    r"collaboration_mode|recommended_plugins|subagent_notification|model_switch|hook_prompt)\b|# AGENTS\.md instructions for )", re.I)
_REPLY = re.compile(r"\s*<send_user_message_question_reply>\s*(.*?)\s*</send_user_message_question_reply>", re.S)
_FILES = re.compile(r"\s*# Files (?:pasted|mentioned) by the user:\s*(.*?)(?:\n## My request[^\n]*\n(.*))?\Z", re.S)
_DELEGATED = re.compile(r"\s*<codex_delegation\b")


def history_folder():
    return Path.home() / ".codex" / "sessions"


def _typed(text):
    """Return the owner's part of one block."""
    if _APP_BLOCK.match(text):
        return ""
    reply = _REPLY.match(text)
    if reply:
        try:
            rows = decode_json(reply[1])
        except ValueError:
            return ""
        lines = [
            f"The AI asked: {row['question']}\nYou chose: {row['answer']}" for row in rows if isinstance(row, dict) and row.get("question") and row.get("answer")
        ] if isinstance(rows, list) else []
        return "\n\n".join(["[Answers given with buttons]", *lines]) if lines else ""
    files = _FILES.match(text)
    if files:
        names = re.findall(r"^## (.+?): [A-Za-z]?:?[\\/]", files[1], re.M)
        note = "[The owner attached: " + "; ".join(name.strip('"') for name in names) + ". Contents not included.]" if names else ""
        return "\n\n".join(part for part in (note, (files[2] or "").strip()) if part)
    return text.strip()


def _message(row):
    payload = row.get("payload")
    if row.get("type") != "response_item" or not isinstance(payload, dict) or payload.get("type") != "message":
        return None
    blocks = [
        block["text"] for block in payload.get("content") or []
        if isinstance(block, dict) and block.get("type") in ("input_text", "output_text", "text") and isinstance(block.get("text"), str)
    ]
    if payload.get("role") == "assistant":
        return "assistant", "\n\n".join(blocks).strip()
    if payload.get("role") != "user":
        return None
    if any(_DELEGATED.match(block) for block in blocks):
        return "system", "[Written by another Codex chat, not by the owner]\n" + "\n\n".join(blocks).strip()
    return "user", "\n\n".join(part for part in map(_typed, blocks) if part)


def read_session(handle, name, limit):
    """Return one conversation and the number of unreadable lines."""
    messages, seen, bad, folder, spoken = [], set(), 0, None, None
    session = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    for _, row, issue in iter_jsonl(handle, limit):
        if issue is not None or not isinstance(row, dict):
            bad += 1
            continue
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if row.get("type") == "session_meta":
            folder = folder or payload.get("cwd")
        if row.get("type") == "realtime_item" and payload.get("type") == "transcript_segment" and isinstance(payload.get("text"), str):
            # Speech arrives in fragments. Join one speaker's fragments into one message.
            role = "user" if payload.get("role") == "user" else "assistant"
            if spoken is not None and spoken["role"] == role:
                spoken["content"][0]["text"] += payload["text"]
            else:
                spoken = {"id": str(payload.get("id")), "role": role, "created_at": row.get("timestamp"),
                          "content": [{"type": "text", "text": "[Spoken]" + payload["text"]}]}
                messages.append(spoken)
            continue
        found = _message(row)
        if found is None or not found[1]:
            continue
        spoken = None
        identity = payload.get("id") if isinstance(payload.get("id"), str) else f"{session}-{len(messages)}"
        if identity in seen:
            continue
        seen.add(identity)
        messages.append({"id": identity, "role": found[0], "created_at": row.get("timestamp"),
                         "content": [{"type": "text", "text": found[1]}]})
    times = [message["created_at"] for message in messages if isinstance(message["created_at"], str)]
    first = next((message["content"][0]["text"] for message in messages if message["role"] == "user"), "")
    title = " ".join(re.sub(r"^\[[^\]]*\]", "", first).split())[:80]
    if messages and isinstance(folder, str):
        messages.insert(0, {
            "id": "folder-" + session, "role": "system", "created_at": times[0] if times else None,
            "content": [{"type": "text", "text": "Codex project folder: " + PureWindowsPath(folder).name}],
        })
    # One chat can continue in a second file with the same session ID, so the file name identifies it.
    return {
        "id": session, "title": title or None, "created_at": min(times, default=None), "updated_at": max(times, default=None),
        "collection_method": "codex_history", "messages": messages,
    }, bad


def _about(path):
    """Read the first line only: which folder the chat belongs to, and whether it is an automated review."""
    with path.open(encoding="utf-8") as handle:
        try:
            payload = json.loads(handle.readline()).get("payload", {})
        except (ValueError, AttributeError):
            return "", ""
    return str(payload.get("cwd") or ""), str(payload.get("thread_source") or "")


def import_history(archive, account, exclude=()):
    """Archive every chat in Codex's local history. The files there are left alone."""
    root = history_folder()
    ensure_plain_path(root)
    if not root.is_dir():
        raise PKVError("NOT_FOUND", "Codex has no local history on this computer.")
    counts = {"archived": 0, "already_archived": 0, "not_readable": 0, "automated_reviews_skipped": 0, "excluded": 0, "messages": 0}
    for path in sorted(root.rglob("*.jsonl")):
        folder, source = _about(path)
        if source == "guardian_review":
            counts["automated_reviews_skipped"] += 1
            continue
        if any(folder.endswith(name) for name in exclude):
            counts["excluded"] += 1
            continue
        manifest, duplicate = archive.add(path, PROVIDER, account)
        if manifest["parse_state"] not in ("parsed", "partial"):
            counts["not_readable"] += 1
            continue
        counts["already_archived" if duplicate else "archived"] += 1
        counts["messages"] += manifest["coverage"]["messages"]
    return counts
