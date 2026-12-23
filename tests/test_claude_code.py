import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pkv import share
from pkv.config import load_config
from pkv.errors import PKVError
from pkv.index.search import refresh
from pkv.ingest import claude_code
from pkv.ingest.archive import Archive
from pkv.layout import initialize
from pkv.vault.service import Vault

HUMAN = {"kind": "human"}


def row(kind, identity, content, **extra):
    return {"type": kind, "uuid": identity, "timestamp": "2026-02-03T04:05:06Z", "cwd": "C:\\Users\\pat\\Kites",
            "message": {"role": kind, "content": content}, **extra}


def block(text):
    return [{"type": "text", "text": text}]


CHAT = [
    {"type": "ai-title", "aiTitle": "Kite design"},
    row("user", "u1", "<system-reminder>\nhidden notice\n</system-reminder>\nBuild a kite in C:\\Users\\pat\\Kites\\one.txt", origin=HUMAN),
    row("assistant", "a1", [{"type": "thinking", "thinking": "secret thought"}]),
    row("assistant", "a2", block("I suggest a carbon spar.")),
    row("assistant", "a3", [{"type": "tool_use", "name": "Read", "input": {"file": "tool input"}}]),
    row("user", "u2", [{"type": "tool_result", "content": "tool output"}]),
    row("user", "u3", "<task-notification>done</task-notification>", origin={"kind": "task-notification"}),
    row("user", "u4", "Summary of earlier work", isCompactSummary=True),
    row("user", "u5", block("[Request interrupted by user]")),
    row("user", "u6", "Permission granted", origin={"kind": "auto-continuation"}),
    {"type": "attachment", "uuid": "q1", "timestamp": "2026-02-03T04:06:06Z", "attachment": {
        "type": "queued_command", "commandMode": "prompt", "prompt": "Also add a tail.", "origin": HUMAN}},
    {"type": "attachment", "uuid": "q2", "timestamp": "2026-02-03T04:06:06Z", "attachment": {
        "type": "queued_command", "commandMode": "task-notification", "prompt": "noise", "origin": {"kind": "task-notification"}}},
    row("user", "u7", 'See <pasted_content id="1">a log line</pasted_content id="1">', origin=HUMAN),
    row("user", "u8", [{"type": "tool_result", "content": "answers"}], toolUseResult={
        "questions": [{"question": "Which color?", "options": [{"label": "Red", "description": "Easy to see"}, {"label": "Blue"}]}],
        "answers": {"Which color?": "Red"}}),
    row("user", "u10", "Background from the first chat", turnOrigin="host_synthetic"),
    row("assistant", "a4", block("You hit a limit"), isApiErrorMessage=True),
]


class ClaudeCodeTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        self.history = base / "history"
        self.enterContext(patch.object(claude_code, "history_folder", return_value=self.history))
        initialize(base / "private")
        self.config = load_config(None, base / "private")
        self.archive = Archive(self.config)

    def write(self, folder, name, rows, tail=""):
        path = self.history / folder / (name + ".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(item) + "\n" for item in rows) + tail, encoding="utf-8")
        return path

    def test_only_what_people_said_is_shared(self):
        path = self.write("C--Kites", "one", CHAT, "broken line\n")
        self.write("C--Skip", "two", CHAT)
        result = claude_code.import_history(self.archive, "code", ["Skip"])
        self.assertEqual((result["archived"], result["messages"]), (1, 7))
        self.assertTrue(path.is_file())
        self.assertEqual(claude_code.import_history(self.archive, "code", ["Skip"])["already_archived"], 1)
        with self.assertRaises(PKVError):
            claude_code.import_history(self.archive, "code", ["Nowhere"])
        vault = Vault(self.config)
        refresh(vault)
        self.assertEqual(share.share(self.config, "claude-code", "code")["shared"], 1)
        shown, = share.conversations(vault)["conversations"]
        self.assertEqual(shown["title"], "Kite design")
        text = share.read_conversation(vault, True, shown["code"])["text"]
        for kept in ("project folder: Kites", "Build a kite in ~\\Kites", "carbon spar", "Also add a tail.", "a log line", "[Pasted text starts]", "You chose: Red (Easy to see)",
                     "Other options: Blue", "not by the owner]\nBackground from"):
            self.assertIn(kept, text)
        for dropped in ("hidden notice", "secret thought", "tool input", "tool output", "task-notification", "noise", "Summary of earlier",
                        "interrupted", "Permission granted", "hit a limit", "pat"):
            self.assertNotIn(dropped, text)
        self.assertTrue(self.archive.verify()["intact"])

    def test_a_forked_chat_does_not_repeat_the_original(self):
        self.write("C--Kites", "one", CHAT)
        more = {**row("user", "u9", "Paint it red.", origin=HUMAN), "timestamp": "2026-02-05T00:00:00Z"}
        self.write("C--Kites", "fork", [*CHAT, more])
        claude_code.import_history(self.archive, "code")
        vault = Vault(self.config)
        refresh(vault)
        share.share(self.config, "claude-code", "code")
        first, second = [share.read_conversation(vault, True, code)["text"] for code in ("c001", "c002")]
        self.assertIn("carbon spar", first)
        self.assertNotIn("carbon spar", second)
        self.assertIn("6 messages here repeat conversation c001", second)
        self.assertIn("Paint it red.", second)

    def test_an_improved_reader_reads_an_archived_chat_again(self):
        self.write("C--Kites", "one", CHAT)
        with patch.object(claude_code, "READER", 1), patch.object(claude_code, "_answers", return_value=""):
            claude_code.import_history(self.archive, "code")
        before, = self.archive.latest_sources().values()
        self.assertEqual(claude_code.import_history(self.archive, "code")["archived"], 1)
        after, = self.archive.latest_sources().values()
        self.assertEqual(before["source_id"], after["source_id"])
        self.assertNotEqual(before["revision_id"], after["revision_id"])
        result = self.archive.verify()
        self.assertEqual((result["intact"], result["blobs"]), (True, 1))

    def test_other_providers_cannot_import_from_the_history_folder(self):
        path = self.write("C--Kites", "one", CHAT)
        with self.assertRaises(PKVError):
            self.archive.add(path, "claude", "code")


if __name__ == "__main__":
    unittest.main()
