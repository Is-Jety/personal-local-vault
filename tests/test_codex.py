import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pkv import share
from pkv.config import load_config
from pkv.index.search import refresh
from pkv.ingest import codex
from pkv.ingest.archive import Archive
from pkv.layout import initialize
from pkv.vault.service import Vault

STAMP = "2026-02-03T04:05:06Z"


def meta(source="user", folder="C:\\Users\\pat\\Kites"):
    return {"type": "session_meta", "timestamp": STAMP, "payload": {"id": "s", "cwd": folder, "thread_source": source}}


def message(role, *texts, name):
    kind = "output_text" if role == "assistant" else "input_text"
    return {"type": "response_item", "timestamp": STAMP, "payload": {
        "type": "message", "id": name, "role": role, "content": [{"type": kind, "text": text} for text in texts]}}


def spoken(role, text):
    return {"type": "realtime_item", "timestamp": STAMP, "payload": {"type": "transcript_segment", "id": "v-" + text, "role": role, "text": text}}


CHAT = [
    meta(),
    message("developer", "developer rules", name="d1"),
    message("user", "# AGENTS.md instructions for C:\\x\n\nproject rules", "<environment_context>\n<cwd>x</cwd>\n</environment_context>", name="u0"),
    message("user", "Build a kite.", name="u1"),
    message("assistant", "I suggest a carbon spar.", name="a1"),
    {"type": "response_item", "timestamp": STAMP, "payload": {"type": "function_call_output", "output": "tool output"}},
    {"type": "event_msg", "timestamp": STAMP, "payload": {"type": "item_completed", "item": {"type": "AgentMessage", "text": "duplicate event"}}},
    message("user", '<send_user_message_question_reply>\n[{"question":"Which color?","answer":"Red"}]\n</send_user_message_question_reply>', name="u2"),
    message("user", "\n# Files pasted by the user:\n\n## \"Kite log\": C:\\Users\\pat\\log.txt\n\n## My request:\nlook at this log", name="u3"),
    spoken("user", " Also add"), spoken("user", " a tail."), spoken("assistant", " Mm-hmm."), spoken("user", " Thanks."),
    message("user", "<realtime_delegation>\nuser: Also add a tail.\n</realtime_delegation>", name="u4"),
    message("user", "<codex_delegation>Review the kite</codex_delegation>", name="u5"),
    message("assistant", "I suggest a carbon spar.", name="a1"),
]


class CodexTests(unittest.TestCase):
    def test_only_what_people_said_is_shared(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        history = base / "history/2026/02"
        history.mkdir(parents=True)
        self.enterContext(patch.object(codex, "history_folder", return_value=base / "history"))
        for name, rows in {"one": CHAT, "review": [meta("guardian_review"), *CHAT[1:]], "other": [meta(folder="C:\\Skip"), *CHAT[1:]]}.items():
            (history / f"{name}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        initialize(base / "private")
        config = load_config(None, base / "private")
        archive = Archive(config)
        result = codex.import_history(archive, "codex", ["Skip"])
        self.assertEqual((result["archived"], result["automated_reviews_skipped"], result["excluded"]), (1, 1, 1))
        vault = Vault(config)
        refresh(vault)
        share.share(config, "codex", "codex")
        shown, = share.conversations(vault)["conversations"]
        self.assertEqual(shown["title"], "Build a kite.")
        text = share.read_conversation(vault, True, shown["code"])["text"]
        for kept in ("project folder: Kites", "carbon spar", "The AI asked: Which color?\nYou chose: Red", "The owner attached: Kite log",
                     "look at this log", "[Spoken] Also add a tail.", "[Spoken] Mm-hmm.", "not by the owner]\n<codex_delegation>"):
            self.assertIn(kept, text)
        for dropped in ("developer rules", "project rules", "environment_context", "tool output", "duplicate event", "realtime_delegation", "pat"):
            self.assertNotIn(dropped, text)
        self.assertEqual(text.count("carbon spar"), 1)
        self.assertTrue(archive.verify()["intact"])


if __name__ == "__main__":
    unittest.main()
