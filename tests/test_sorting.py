import base64
import io
import json
import os
import socket
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from pkv import share, sorting
from pkv.config import load_config
from pkv.errors import PKVError
from pkv.layout import initialize
from pkv.vault.service import Vault

from test_organize import conversation

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
FIXTURES = Path(__file__).parent / "fixtures"


def word(text):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as package:
        package.writestr("word/document.xml", f"<w:document><w:p><w:t>{text}</w:t></w:p><w:p><w:t>Second &amp; last</w:t></w:p></w:document>")
    return data.getvalue()


class SortingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        initialize(self.root)
        self.config = load_config(None, self.root)
        self.folder = self.root / "intake/Shared Intake"
        self.vault = Vault(self.config)

    def drop(self, name, data):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        os.utime(path, (datetime(2026, 3, 4, 12).timestamp(),) * 2)

    def left(self):
        return sorted(path.relative_to(self.folder).as_posix() for path in self.folder.rglob("*"))

    def rows(self, **options):
        return {row["title"]: row for row in share.conversations(self.vault, **options)["conversations"]}

    def test_everything_dropped_in_is_recognized(self):
        self.drop("kite plan.txt", "My kite has a carbon spar. Mail pat@example.com.")
        self.drop("sub/readme.md", "# Glue\n\nDries in an hour.")
        self.drop("table.csv", "part,cost\nspar,12")
        self.drop("letter.docx", word("Dear kite club"))
        self.drop("claude.json", json.dumps([conversation("Shed pump", ("human", "The pump leaks."), ("assistant", "Tighten it."))]))
        keep = {"title": "Buy string", "textContent": "Red string", "createdTimestampUsec": 1600000000000001,
                "userEditedTimestampUsec": 1600000000000001}
        self.drop("Keep/Buy string.json", json.dumps(keep))
        self.drop("Keep/Buy string.html", "<html>Red string</html>")
        self.drop("photo.png", PNG)
        self.drop("odd.bin", b"\x00\x01\x02")
        self.drop("broken.zip", b"PK not a real package\x00")
        result = sorting.sort(self.config)
        self.assertEqual(result["left_in_shared_intake"], [])
        self.assertEqual(result["sorted"], {"documents": 4, "claude_conversations": 1, "google-keep_conversations": 1,
                                            "web_copies_of_keep_notes": 1, "files_to_describe": 3})
        self.assertEqual(result["sensitive_details_removed"], {"email": 1})
        self.assertEqual(self.left(), ["AGENTS.md", "broken.zip", "odd.bin", "photo.png"])
        rows = self.rows()
        self.assertEqual(set(rows), {"kite plan", "readme", "table", "letter", "Shed pump", "Buy string", "photo", "odd", "broken"})
        self.assertEqual((rows["kite plan"]["date"], rows["photo"]["look_at"]), ("2026-03-04", "Shared Intake/photo.png"))
        text = {name: share.read_conversation(self.vault, True, row["code"])["text"] for name, row in rows.items()}
        self.assertIn("===== DOCUMENT =====\n\nMy kite has a carbon spar. Mail [email removed]", text["kite plan"])
        self.assertIn("Dear kite club\nSecond & last", text["letter"])
        self.assertIn("spar,12", text["table"])
        self.assertIn("===== OWNER", text["Buy string"])
        self.assertIn("File without readable text: photo.png\nType: png", text["photo"])
        self.assertTrue(self.vault.archive.verify()["intact"])
        # Sorting again changes nothing and keeps the codes.
        self.assertEqual(sorting.sort(self.config)["sorted"], {"files_to_describe": 3})
        self.assertEqual({name: row["code"] for name, row in self.rows().items()}, {name: row["code"] for name, row in rows.items()})

    def test_a_picture_leaves_once_it_is_described(self):
        self.drop("photo.png", PNG)
        self.drop("tool.exe", b"MZ\x00\x01")
        sorting.sort(self.config)
        rows = self.rows()
        self.assertEqual(share.picture(self.vault, rows["photo"]["code"]), (PNG, "image/png"))
        with self.assertRaises(PKVError):
            share.picture(self.vault, rows["tool"]["code"])
        saved = share.save_summary(self.vault, True, rows["photo"]["code"], title="A single dot", body="A picture of one dot.")
        share.save_summary(self.vault, True, rows["tool"]["code"], title="A program", body="A Windows program that was not run.")
        self.assertEqual(self.left(), ["AGENTS.md"])
        self.assertEqual(self.rows(waiting_only=True), {})
        notes = {note["properties"]["title"]: note["body"] for note in self.vault.read_registered() if note["properties"]["type"] == "summary"}
        self.assertRegex(notes["A single dot"], r"\[View original\]\(\.\./13-Archive/Documents/photo\.png\)")
        self.assertRegex(notes["A program"], r"\[View original\]\(file:[^)]+\.txt\)")
        self.assertTrue(self.vault.validate()["valid"])
        shown = share.save_summary(self.vault, True, rows["photo"]["code"], title="A dot", body="One dot.")
        self.assertEqual((shown["id"], shown["revision"]), (saved["id"], 2))
        # Dropping the same picture again does not ask for it to be described twice.
        self.drop("again.png", PNG)
        self.assertEqual(sorting.sort(self.config)["sorted"], {"already_described": 1})
        self.assertEqual(self.left(), ["AGENTS.md"])

    def test_a_newer_export_updates_the_same_conversation(self):
        for number, extra in enumerate(((), (("human", "It still leaks."),))):
            turns = (("human", "The pump leaks."), ("assistant", "Tighten it."), *extra)
            self.drop(f"export{number}.json", json.dumps([conversation("Shed pump", *turns)]))
            sorting.sort(self.config)
        row, = self.rows().values()
        self.assertIn("It still leaks.", share.read_conversation(self.vault, True, row["code"])["text"])

    def test_a_locked_file_stays_and_the_rest_continue(self):
        self.drop("a.txt", "One")
        self.drop("b.txt", "Two")
        real = Path.unlink

        def locked(path, *args, **kwargs):
            if path.name == "a.txt":
                raise PermissionError
            return real(path, *args, **kwargs)

        with patch.object(Path, "unlink", locked):
            result = sorting.sort(self.config)
        self.assertEqual((len(result["left_in_shared_intake"]), self.left()), (1, ["AGENTS.md", "a.txt"]))
        self.assertEqual(set(self.rows()), {"a", "b"})


if __name__ == "__main__":
    unittest.main()
