import json
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pkv import share
from pkv.config import load_config
from pkv.index.search import refresh
from pkv.ingest.archive import Archive
from pkv.ingest.keep import import_notes
from pkv.layout import initialize
from pkv.vault.service import Vault


class KeepTests(unittest.TestCase):
    def test_notes_become_the_owners_words(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        initialize(root)
        folder = root / "intake/Shared Intake/Keep"
        folder.mkdir()
        base = {"createdTimestampUsec": 1600000000000001, "userEditedTimestampUsec": 1600000100000000, "isTrashed": False}
        for name, extra in {
            "Kite": {"title": "Kite", "textContent": "A box kite with a carbon spar. pat@example.com"},
            "List": {"title": "", "listContent": [{"text": "Glue", "isChecked": True}, {"text": "String", "isChecked": False}],
                     "createdTimestampUsec": 1600000000000002},
        }.items():
            (folder / f"{name}.json").write_text(json.dumps({**base, **extra}), encoding="utf-8")
        (folder / "other.json").write_text('{"a": 1}', encoding="utf-8")
        config = load_config(None, root)
        archive = Archive(config)
        self.assertEqual(import_notes(archive, "keep"), {"archived": 2, "already_archived": 0, "not_readable": 1})
        self.assertTrue((folder / "Kite.json").is_file())
        vault = Vault(config)
        refresh(vault)
        self.assertEqual(share.share(config, "google-keep", "keep")["shared"], 2)
        rows = share.conversations(vault)["conversations"]
        self.assertEqual((rows[0]["title"], rows[0]["date"]), ("Kite", "2020-09-13"))
        texts = [share.read_conversation(vault, True, row["code"])["text"] for row in rows]
        self.assertIn("===== OWNER 2020-09-13 =====\n\nA box kite", texts[0])
        self.assertNotIn("pat@", texts[0])
        self.assertIn("- [x] Glue\n- [ ] String", texts[1])
        self.assertTrue(archive.verify()["intact"])


if __name__ == "__main__":
    unittest.main()
