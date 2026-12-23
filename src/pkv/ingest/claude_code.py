"""Read a Claude Code chat file and keep what the owner and Claude said.

The archive stores the whole file. This adapter leaves out tool calls, tool
output, hidden reasoning and text the app inserted on the owner's behalf.
"""
import re
from pathlib import Path, PureWindowsPath

from ..config import ensure_plain_path
from ..errors import PKVError
from .jsondoc import iter_jsonl

KIND = "claude-code-session-v1"
PROVIDER = "claude-code"
# Raise this when the adapter reads more from the same file, so an archived chat can be read again.
READER = 2
_INSERTED = re.compile(
    r"<(system-reminder|local-command-caveat|local-command-stdout|command-name|command-message|command-args|"
    r"tools-used-before-summary|ci-monitor-event|side-sessions-event|task-notification|agent-message)\b[^>]*>.*?</\1\b[^>]*>", re.S)
_PASTED = re.compile(r"<pasted_content\b[^>]*>(.*?)</pasted_content\b[^>]*>", re.S)
_NOTICE = re.compile(r"\s*\[Request interrupted by user[^\]]*\]\s*")


def history_folder():
    return Path.home() / ".claude" / "projects"


def _text(content):
    if isinstance(content, list):
        content = "\n\n".join(
            block["text"] for block in content
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
        )
    return content if isinstance(content, str) else ""


def _typed(content):
    text = _INSERTED.sub("", _text(content))
    text = _PASTED.sub(lambda match: f"[Pasted text starts]\n{match[1].strip()}\n[Pasted text ends]", text)
    return "" if _NOTICE.fullmatch(text) else text.strip()


def _by_owner(origin):
    """The app marks automated messages with another origin. Older rows have none."""
    return origin is None or (isinstance(origin, dict) and origin.get("kind") == "human")


def _answers(result):
    """The owner's choices when Claude asked a question with buttons."""
    if not isinstance(result, dict) or not isinstance(result.get("questions"), list) or not isinstance(result.get("answers"), dict):
        return ""
    lines = []
    for item in result["questions"]:
        question = item.get("question") if isinstance(item, dict) else None
        answer = result["answers"].get(question) if isinstance(question, str) else None
        if not answer:
            continue
        answer = ", ".join(map(str, answer)) if isinstance(answer, list) else str(answer)
        options = [option for option in item.get("options") or [] if isinstance(option, dict)]
        meaning = next((option.get("description") for option in options if option.get("label") == answer), None)
        others = [str(option.get("label")) for option in options if option.get("label") != answer]
        lines += [f"The AI asked: {question}", f"You chose: {answer}" + (f" ({meaning})" if meaning else "")]
        if others:
            lines.append("Other options: " + "; ".join(others))
        lines.append("")
    return "\n".join(["[Answers given with buttons]", *lines]).strip() if lines else ""


def _message(row):
    kind, identity = row.get("type"), row.get("uuid")
    if row.get("isSidechain") or not isinstance(identity, str):
        return None
    body = row.get("message") if isinstance(row.get("message"), dict) else {}
    if kind == "user" and not row.get("isMeta") and not row.get("isCompactSummary") and _by_owner(row.get("origin")):
        answers = _answers(row.get("toolUseResult"))
        role, text = "user", answers or _typed(body.get("content"))
        if text and not answers and row.get("turnOrigin") == "host_synthetic":
            role, text = "system", "[Written by another Claude session or the app, not by the owner]\n" + text
    elif kind == "attachment" and isinstance(row.get("attachment"), dict):
        # Messages the owner sent while Claude was still working.
        sent = row["attachment"]
        if sent.get("type") != "queued_command" or sent.get("commandMode") != "prompt" or not _by_owner(sent.get("origin")):
            return None
        role, text = "user", _typed(sent.get("prompt"))
    elif kind == "assistant" and not row.get("isApiErrorMessage"):
        role, text = "assistant", _text(body.get("content")).strip()
    else:
        return None
    if not text:
        return None
    return {"id": identity, "role": role, "created_at": row.get("timestamp"), "content": [{"type": "text", "text": text}]}


def read_session(handle, name, limit):
    """Return one conversation and the number of unreadable lines."""
    title = custom = folder = None
    messages, seen, bad = [], set(), 0
    for _, row, issue in iter_jsonl(handle, limit):
        if issue is not None or not isinstance(row, dict):
            bad += 1
            continue
        custom = row.get("customTitle") or custom
        title = row.get("aiTitle") or row.get("summary") or title
        folder = folder or row.get("cwd")
        message = _message(row)
        if message is not None and message["id"] not in seen:
            seen.add(message["id"])
            messages.append(message)
    title = custom or title
    times = [message["created_at"] for message in messages if isinstance(message["created_at"], str)]
    session = name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    if messages and isinstance(folder, str):
        messages.insert(0, {
            "id": "folder-" + session, "role": "system", "created_at": times[0] if times else None,
            "content": [{"type": "text", "text": "Claude Code project folder: " + PureWindowsPath(folder).name}],
        })
    return {
        "id": session, "title": title if isinstance(title, str) else None,
        "created_at": min(times, default=None), "updated_at": max(times, default=None),
        "collection_method": "claude_code_history", "messages": messages,
    }, bad


def import_history(archive, account, exclude=()):
    """Archive every chat in Claude Code's local history. The files there are left alone."""
    root = history_folder()
    ensure_plain_path(root)
    if not root.is_dir():
        raise PKVError("NOT_FOUND", "Claude Code has no local history on this computer.")
    folders = [path for path in sorted(root.iterdir()) if path.is_dir()]
    unknown = [name for name in exclude if not any(path.name.endswith(name) for path in folders)]
    if unknown:
        raise PKVError("INVALID_INPUT", "An excluded folder does not match any history folder.")
    counts = {"archived": 0, "already_archived": 0, "not_readable": 0, "messages": 0}
    for folder in folders:
        if any(folder.name.endswith(name) for name in exclude):
            continue
        for path in sorted(folder.glob("*.jsonl")):
            manifest, duplicate = archive.add(path, PROVIDER, account)
            if manifest["parse_state"] not in ("parsed", "partial"):
                counts["not_readable"] += 1
                continue
            counts["already_archived" if duplicate else "archived"] += 1
            counts["messages"] += manifest["coverage"]["messages"]
    return counts
