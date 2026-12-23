import asyncio
import importlib.util
import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pkv import clean, intake, share, sorting
from pkv.forget import forget
from pkv.config import load_config
from pkv.errors import PKVError
from pkv.index.search import get_note, search
from pkv.layout import initialize
from pkv.vault.service import Vault
from test_books import pdf

PROJECT = Path(__file__).resolve().parents[1]
LETTER = """Kite repair for Ann Reef

Ann Reef lives at 12 Imaginary Lane. Mail ann@example.com, password: Tangerine-42!
The spar broke. ANN  REEF also asked about Annual checks.
"""


class CleanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        initialize(self.root)
        self.config = load_config(None, self.root)
        self.private, self.shared = self.root / "intake/Private Intake", self.root / "intake/Shared Intake"

    def drop(self, name="Letter for Ann Reef.txt", data=LETTER.encode()):
        (self.private / name).write_bytes(data)
        return clean.files(self.config)["files"][0]["code"]

    def page(self):
        return next((self.private / clean.TO_CHECK).glob("*.md"))

    def number(self):
        return self.page().read_text(encoding="utf-8").split("Approval number: ")[1][:4]

    def test_a_file_is_cleaned_checked_and_shared(self):
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        code = self.drop()
        text = clean.read(self.config, code)["text"]
        self.assertNotIn("ann@example.com", text)
        self.assertNotIn("Tangerine", text)
        result = clean.clean(self.config, code, ["Ann Reef", "12 Imaginary Lane", "Nobody Here"])
        self.assertEqual((result["removed_now"], result["not_found"]), (4, ["Nobody Here"]))
        self.assertNotIn(self.number(), json.dumps(result))
        self.assertNotIn(self.number(), json.dumps(clean.read(self.config, code)))
        self.assertNotIn("Reef", self.page().name)
        for wrong in ("", "0000"):
            with self.assertRaises(PKVError):
                clean.finish(self.config, code, wrong)
        self.assertEqual(list(self.shared.glob("*.md")), [self.shared / "AGENTS.md"])
        page = self.page()
        page.write_text(page.read_text(encoding="utf-8").replace("The spar broke.", "The spar snapped."), encoding="utf-8")  # The owner's own edit.
        clean.finish(self.config, code, self.number())
        self.assertEqual(clean.files(self.config)["total"], 0)
        self.assertEqual([path.name for path in self.private.rglob("*") if path.is_file()], ["AGENTS.md"])
        shared, = [path for path in self.shared.glob("*.md") if path.name != "AGENTS.md"]
        final = shared.read_text(encoding="utf-8")
        for gone in ("Reef", "Imaginary", "example.com", "Tangerine", "Approval", "REEF"):
            self.assertNotIn(gone, final + shared.name)
        for kept in ("The spar snapped.", "Annual checks"):
            self.assertIn(kept, final)
        archive = Vault(self.config).archive
        self.assertTrue(archive.verify()["intact"])
        self.assertIn(LETTER.encode(), [path.read_bytes() for path in archive.blobs.rglob("*") if path.is_file()])
        # The cleaned text can then be filed, and nothing in the vault holds a private detail.
        self.assertEqual(sorting.sort(self.config)["sorted"], {"documents": 1})
        row, = share.conversations(Vault(self.config))["conversations"]
        share.save_summary(Vault(self.config), True, row["code"], title="Kite repair", body="The spar snapped.")
        vault = "".join(path.read_text(encoding="utf-8") + path.name for path in (self.root / "vault").rglob("*.md"))
        for gone in ("Reef", "Imaginary", "ann@example.com", "Tangerine"):
            self.assertNotIn(gone, vault)
        self.assertTrue(Vault(self.config).validate()["valid"])

    def test_more_can_be_taken_out_and_the_number_changes(self):
        code = self.drop()
        with patch.object(clean.secrets, "randbelow", side_effect=[1, 2, 3]):
            clean.clean(self.config, code, ["Ann Reef"])
            self.assertEqual(self.number(), "1001")
            clean.clean(self.config, code, ["12 Imaginary Lane"])
            self.assertEqual(self.number(), "1002")
            with self.assertRaises(PKVError):
                clean.finish(self.config, code, "1001")
            for _ in range(2):
                with self.assertRaises(PKVError):
                    clean.finish(self.config, code, "9999")
            with self.assertRaisesRegex(PKVError, "Too many"):
                clean.finish(self.config, code, "1002")
            clean.clean(self.config, code, [])
        text = self.page().read_text(encoding="utf-8")
        self.assertNotIn("Reef", text)
        self.assertNotIn("Imaginary", text)
        self.assertEqual(len(list((self.private / clean.TO_CHECK).iterdir())), 1)
        clean.finish(self.config, code, "1003")

    def test_a_first_name_left_alone_is_pointed_out(self):
        code = self.drop("note.txt", b"Ann Reef of 3 Fern Lane wrote. Ann will dig, not Annual Bob. The lane is a reef.")
        result = clean.clean(self.config, code, ["Ann Reef", "3 Fern Lane"])
        self.assertEqual(result["possible_leftovers"], ["Ann"])
        self.assertIn("please check: Ann\n", self.page().read_text(encoding="utf-8"))
        self.assertEqual(clean.clean(self.config, code, [])["possible_leftovers"], ["Ann"])  # Still there, so it is said again.
        self.assertEqual(clean.clean(self.config, code, ["Ann"])["possible_leftovers"], [])
        text = self.page().read_text(encoding="utf-8")
        self.assertNotIn("please check", text)
        self.assertIn("not Annual Bob. The lane is a reef.", text)
        clean.finish(self.config, code, self.number())

    def test_the_archive_keeps_the_name_and_can_forget_the_file(self):
        def everything():
            return {path.relative_to(self.root).as_posix(): path.read_bytes() for path in self.root.rglob("*") if path.is_file()}

        copies = self.root / "archive/Private files"
        for number, name in enumerate(("Letter for Ann Reef.txt", "Other (old) #1.txt"), 1):
            code = self.drop(name, LETTER.encode() + b"x" * number)
            clean.clean(self.config, code, ["Ann Reef", "12 Imaginary Lane"])
            clean.finish(self.config, code, self.number())
        self.assertEqual((copies / "Letter for Ann Reef.txt").read_bytes(), LETTER.encode() + b"x")
        self.assertEqual(sorted(path.name for path in copies.iterdir()), ["Letter for Ann Reef.txt", "Other (old) 1.txt"])
        vault = Vault(self.config)
        self.assertTrue(vault.validate()["valid"])
        # The name is nowhere in the vault, not even in a link, because an AI may read those files.
        self.assertNotIn("Reef", "".join(str(path) + path.read_text(encoding="utf-8") for path in (self.root / "vault").rglob("*.md")))
        for cloud in (True, False):
            found = search(vault, query="Reef", kind=None, scope="vault", limit=10, cursor=None, explain=False, verify_live=True, cloud=cloud)
            self.assertEqual(found[0]["results"], [])
        for note in vault.read_registered():
            self.assertNotIn("Reef", str(get_note(vault, note["properties"]["id"], 2000, None, verify_live=True, cloud=False)))
        with self.assertRaises(PKVError):
            forget(self.config, "Somebody else.txt", confirmed=True)
        before = everything()
        self.assertFalse(forget(self.config, "letter for ann reef.txt")["deleted"])
        self.assertEqual(everything(), before)
        self.assertTrue(forget(self.config, "Letter for Ann Reef.txt", confirmed=True)["deleted"])
        left = [name for name, data in everything().items() if b"Ann Reef lives" in data or "Ann Reef" in name or b"Letter for Ann" in data]
        self.assertTrue(left)  # The other letter has the same words.
        self.assertFalse([name for name, data in everything().items() if LETTER.encode() + b"x" == data or "Ann Reef" in name or b"Letter for Ann" in data])
        self.assertTrue((copies / "Other (old) 1.txt").is_file())
        vault = Vault(self.config)
        self.assertTrue(vault.archive.verify()["intact"])
        self.assertEqual(vault.archive.verify()["batches"], 1)
        self.assertTrue(vault.validate()["valid"])
        # The same file can come back later.
        code = self.drop("Letter for Ann Reef.txt", LETTER.encode() + b"x")
        clean.clean(self.config, code, [])
        clean.finish(self.config, code, self.number())
        self.assertTrue(Vault(self.config).archive.verify()["intact"])

    def test_other_kinds_of_file(self):
        code = self.drop("scan.pdf", pdf("Dear Ann Reef, the kite is ready.", "Second page."))
        self.assertIn("Second page.", clean.read(self.config, code)["text"])
        clean.clean(self.config, code, ["Ann Reef"])
        clean.finish(self.config, code, self.number())
        self.assertTrue((self.shared / "scan.md").is_file())
        (self.private / "photo.png").write_bytes(b"\x89PNG")
        row, = clean.files(self.config)["files"]
        self.assertFalse(row["can_be_cleaned"])
        with self.assertRaises(PKVError):
            clean.clean(self.config, row["code"], [])

    def test_nothing_is_lost_when_the_archive_fails(self):
        code = self.drop()
        clean.clean(self.config, code, [])
        with patch.object(intake, "check_file", return_value=False), self.assertRaises(PKVError):
            clean.finish(self.config, code, self.number())
        self.assertTrue((self.private / "Letter for Ann Reef.txt").is_file())
        clean.finish(self.config, code, self.number())
        self.assertEqual(len([path for path in self.shared.glob("*.md") if path.name != "AGENTS.md"]), 1)

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "Needs the pinned MCP dependency")
    def test_only_a_local_cleaner_has_the_private_tools(self):
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters

        async def names(*flags):
            settings = StdioServerParameters(
                command=sys.executable, args=["-B", "-m", "pkv", "--root", str(self.root), "mcp", "serve", *flags],
                env={"PYTHONPATH": str(PROJECT / "src")})
            async with Client(settings, read_timeout_seconds=30) as client:
                return {tool.name for tool in (await client.list_tools()).tools}

        private = {"list_private_files", "read_private_file", "clean_private_file", "share_cleaned_file"}
        self.assertEqual(asyncio.run(names("--audience", "local", "--clean")), private)
        for flags in ((), ("--organize",), ("--audience", "local", "--organize")):
            self.assertFalse(asyncio.run(names(*flags)) & private)
        with self.assertRaises(BaseException):
            asyncio.run(names("--clean"))


if __name__ == "__main__":
    unittest.main()
