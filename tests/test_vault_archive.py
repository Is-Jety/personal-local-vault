import json
import re
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

from pkv import drafts, intake, share, sorting, vault_archive
from pkv.books import library
from pkv.config import load_config
from pkv.errors import PKVError
from pkv.ingest.storage import atomic_json, read_json
from pkv.layout import initialize
from pkv.originals import Originals
from pkv.vault.graph import color_graph
from pkv.vault.service import Vault
from pkv.vault_archive import readable
from test_books import pdf
from test_sorting import PNG, conversation


class VaultArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        initialize(self.root)
        self.config = load_config(None, self.root)
        self.shared = self.root / "intake/Shared Intake"
        self.files = self.root / "vault/13-Archive"

    def drop(self, name, data):
        path = self.shared / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))

    def names(self):
        return sorted(path.relative_to(self.files).as_posix() for path in self.files.rglob("*") if path.is_file())

    def opened(self, note, label):
        target = re.search(rf"\[{label}\]\(([^)]+)\)", note["body"])[1]
        self.assertFalse(target.startswith("file:"))
        return ((self.root / "vault" / note["path"]).parent / unquote(target)).resolve()

    def notes(self, kind):
        return {note["properties"]["title"]: note for note in Vault(self.config).read_registered() if note["properties"]["type"] == kind}

    def summarize(self):
        vault = Vault(self.config)
        for row in share.conversations(vault)["conversations"]:
            share.save_summary(vault, True, row["code"], title="About " + row["title"], body="A short summary.")

    def test_shared_things_are_kept_whole_and_linked(self):
        self.drop("chat.json", json.dumps([conversation("Shed pump", ("human", "It leaks. Mail me at ann@example.com"), ("assistant", "Tighten it."))]))
        self.drop("kite [v2] #1.md", "My kite has a spar.")
        self.drop("photo.png", PNG)
        self.drop("Books/Kite Knots.pdf", pdf("All about bowlines " * 5, "The second page " * 5))
        sorting.sort(self.config)
        self.assertNotIn("photo.png", " ".join(self.names()))  # Nobody has looked at it yet.
        self.summarize()
        names = self.names()
        self.assertEqual([name.split("/")[0] for name in names], ["Books", "Conversations", "Documents", "Documents"])
        self.assertIn("Books/Kite Knots.pdf", names)
        self.assertIn("Documents/photo.png", names)
        notes = self.notes("summary")
        chat = self.opened(notes["About Shed pump"], "View original").read_text(encoding="utf-8")
        self.assertIn("Tighten it.", chat)
        self.assertIn("[email removed]", chat)
        self.assertNotIn("ann@example.com", chat)
        self.assertEqual(self.opened(notes["About photo"], "View original").read_bytes(), PNG)
        vault = Vault(self.config)
        library.save_page(vault, True, "b001", title="Kite Knots", body="A book on knots.")
        self.assertEqual(self.opened(self.notes("book")["Kite Knots"], "Open the book"), (self.files / "Books/Kite Knots.pdf").resolve())
        self.assertTrue(Vault(self.config).validate()["valid"])
        (self.files / "Books/Kite Knots.pdf").unlink()
        self.assertEqual(Vault(self.config).validate()["issues"], {"generated_link_missing": 1, "vault_archive_file_missing": 1})

    def test_a_newer_export_replaces_the_same_file(self):
        for extra in ((), (("human", "It still leaks."),)):
            self.drop("chat.json", json.dumps([conversation("Shed pump", ("human", "It leaks."), *extra)]))
            sorting.sort(self.config)
        name, = self.names()
        self.assertIn("It still leaks.", (self.files / name).read_text(encoding="utf-8"))

    def test_an_older_vault_is_brought_up_to_date(self):
        """Notes written before this folder existed link to random names in the private archive."""
        self.drop("chat.json", json.dumps([conversation("Shed pump", ("human", "It leaks."))]))
        self.drop("Books/Kite Knots.pdf", pdf("All about bowlines " * 5))
        closed = patch("pkv.vault_archive.VaultArchive._target", return_value=None)
        with closed, patch.object(share, "publish"), patch.object(library, "publish"):
            sorting.sort(self.config)
            self.summarize()
            library.save_page(Vault(self.config), True, "b001", title="Kite Knots", body="A book on knots.")
        self.assertIn("(file:", self.notes("summary")["About Shed pump"]["body"])
        self.assertEqual(self.names(), [])
        result = share.publish_all(self.config)
        self.assertEqual((result["books"], result["conversations"], result["notes_linked"]), (1, 1, 2))
        self.assertIn("It leaks.", self.opened(self.notes("summary")["About Shed pump"], "View original").read_text(encoding="utf-8"))
        self.assertTrue(self.opened(self.notes("book")["Kite Knots"], "Open the book").is_file())
        self.assertEqual(share.publish_all(self.config)["notes_linked"], 0)
        self.assertTrue(Vault(self.config).validate()["valid"])

    def test_a_private_original_stays_out_and_the_approved_text_comes_in(self):
        from pkv.ingest.archive import Archive

        path = self.root / "intake/Private Intake/diary.txt"
        path.write_text("My PIN is 4821 and I met Zed.", encoding="utf-8")
        archive = Archive(self.config)
        manifest, _ = archive.add(path, "generic", "private-intake")
        row = manifest["records"][0]
        Vault(self.config)
        from pkv.index.search import refresh

        refresh(Vault(self.config))
        for hidden in (False, True):
            code = drafts.write(self.config, "A meeting", "The owner met a friend.", {
                "source_id": row["source_id"], "revision_id": row["revision_id"], "conversation_date": None,
                "removed": {}, "unmatched_model_findings": [], "evidence": {}})
            self.assertEqual(len(self.names()), int(hidden))
            drafts.approve(self.config, [code], hidden=hidden)
            note = self.notes("summary")["A meeting"]
            text = self.opened(note, "View cleaned copy").read_text(encoding="utf-8")
            self.assertIn("met a friend", text)
            self.assertNotIn("4821", text)
            self.assertRegex(note["body"], r"\[View original\]\(file:")
            self.assertEqual(self.names(), ["Documents/A meeting.md"])
            read = lambda cloud: share.read_original(Vault(self.config), cloud, note["properties"]["id"])["text"]
            self.assertIn("met a friend", read(False))
            if hidden:
                with self.assertRaises(PKVError):
                    read(True)
            else:
                self.assertIn("met a friend", read(True))
        self.assertTrue(Vault(self.config).validate()["valid"])

    def test_ai_reads_shared_originals_but_not_unshared_ones(self):
        self.drop("chat.json", json.dumps([conversation("Shed pump", ("human", "It leaks."))]))
        sorting.sort(self.config)
        self.summarize()
        vault = Vault(self.config)
        note = self.notes("summary")["About Shed pump"]["properties"]
        self.assertIn("It leaks.", share.read_original(vault, True, note["id"])["text"])
        self.assertIn("It leaks.", share.read_original(vault, True, note["sources"][0])["text"])
        vault.set_hidden(note["id"], True)
        for identity in (note["id"], note["sources"][0], "src_00000000-0000-0000-0000-000000000000", "../x"):
            with self.assertRaises(PKVError):
                share.read_original(vault, True, identity)

    def test_notes_link_straight_to_archived_items(self):
        from pkv import organize

        self.drop("a.json", json.dumps([conversation("Shed pump", ("human", "It leaks."))]))
        self.drop("Books/Kite Knots.pdf", pdf("All about bowlines " * 5))
        sorting.sort(self.config)
        vault = Vault(self.config)
        rows = {row["title"]: row for row in share.list_originals(vault, True)["originals"]}
        self.assertEqual({name: row["came_from"] for name, row in rows.items()}, {"Shed pump": "claude", "Kite Knots": "book"})
        chat, book = rows["Shed pump"]["id"], rows["Kite Knots"]["id"]
        self.assertIn("It leaks.", share.read_original(vault, True, chat)["text"])
        summary = share.save_summary(vault, True, chat, title="Pump", body="It leaks.")["id"]
        body = f"See [the book]({book}) and [the chat]({chat})."
        top = organize.save_topic(vault, True, title="Shed", body=body, sources=[summary], category="project")
        self.assertEqual(organize.read_topic(vault, True, top["id"])["body"], body)
        self.assertEqual(share.list_originals(vault, True)["total"], 0)
        shown = next(row for row in share.list_originals(vault, True, False)["originals"] if row["id"] == book)
        self.assertEqual((shown["files"], shown["files_without_a_link"], shown["linked_from"]), (1, 0, [top["id"]]))
        other = organize.save_topic(vault, True, title="Garden", body="All of it.", sources=[summary], category="project")
        organize.move_topic(vault, True, top["id"], other["id"])
        self.assertEqual(organize.read_topic(vault, True, top["id"])["body"], body)
        note = next(note for note in vault.read_registered() if note["properties"]["id"] == top["id"])
        self.assertTrue(self.opened(note, "the book").is_file())
        self.assertTrue(vault.validate()["valid"])
        with self.assertRaises(PKVError):
            organize.save_topic(vault, True, title="Bad", body="[x](b999)", sources=[summary], category="project")
        vault.set_hidden(summary, True)
        self.assertNotIn(chat, [row["id"] for row in share.list_originals(vault, True, False)["originals"]])
        with self.assertRaises(PKVError):
            share.read_original(vault, True, chat)

    def test_a_removed_conversation_stays_out(self):
        chats = [conversation("Bridge", ("human", "Hey, a deck?")), conversation("Shed pump", ("human", "It leaks."))]
        self.drop("a.json", json.dumps(chats))
        sorting.sort(self.config)
        codes = {row["title"]: row["id"] for row in share.list_originals(Vault(self.config), True)["originals"]}
        share.save_summary(Vault(self.config), True, codes["Shed pump"], title="Pump", body="It leaks.")
        with self.assertRaises(PKVError):
            share.remove(self.config, codes["Shed pump"])
        self.assertEqual(share.remove(self.config, codes["Bridge"])["removed"], codes["Bridge"])
        chats[0] = conversation("Bridge", ("human", "Hey, a deck?"), ("assistant", "Done."))
        self.drop("b.json", json.dumps(chats))  # A newer export brings the same conversation again.
        sorting.sort(self.config)
        share.publish_all(self.config)
        vault = Vault(self.config)
        self.assertEqual([name for name in self.names() if "Bridge" in name], [])
        self.assertEqual([note["path"] for note in vault.read_registered() if "ridge" in note["path"]], [])
        self.assertEqual([row["title"] for row in share.conversations(vault)["conversations"]], ["Shed pump"])
        with self.assertRaises(PKVError):
            share.read_original(vault, False, codes["Bridge"])
        self.assertNotIn("ridge", "".join(path.read_text(encoding="utf-8") for path in (self.root / "vault").rglob("*.md")))
        self.assertTrue(vault.validate()["valid"])
        self.assertTrue(vault.archive.verify()["intact"])

    def test_a_web_address_is_taken_out_of_an_older_name(self):
        self.drop("chat.json", json.dumps([conversation("(https://example.com/watch?v=a-b) Fetch this page", ("human", "Fetch it."), ("assistant", "Done."))]))
        with patch.object(vault_archive, "_no_address", side_effect=lambda title: title):
            sorting.sort(self.config)
            self.summarize()
        old, = self.names()
        self.assertIn("example.com", old)
        self.assertEqual(share.publish_all(self.config)["notes_linked"], 1)
        new, = self.names()
        self.assertRegex(new, r"^Conversations/[\d-]* ?Fetch this page\.md$")
        note, = self.notes("summary").values()
        self.assertEqual(self.opened(note, "View original"), (self.files / new).resolve())
        share.publish_all(self.config)
        self.assertEqual(self.names(), [new])
        self.assertTrue(Vault(self.config).validate()["valid"])

    def test_old_text_cannot_load_or_link_anything(self):
        page = readable("A #tag <b>", "2026-01-02", "\n".join([
            "===== OWNER 2026-01-02 =====", "![x](https://example.com/a.png) [[Note]] <img src=x> #plan [a.py](src/a.py) [ok](https://example.com)",
            "# Big heading", "Use `<T>` here", "```dataview", "LIST <b> [[raw]]", "===== AI =====", "After an open block <i>",
            "[Get it](<~/a b/Knots (old) - S.txt>) [b](C:/x/n (old).txt) [site](<https://example.com/x>)", "In [`web/`](/x/web) use `a [c](d)`"]))
        for active in ("![x]", " [[Note]]", "<img", " #plan", "[a.py](", "dataview", "<i>", "\n# Big", "[Get it](", "[b]("):
            self.assertNotIn(active, page)
        for kept in ("[ok](https://example.com)", "`<T>`", "LIST <b> [[raw]]", "## Owner 2026-01-02", "a.py (src/a.py)", "Get it (~/a b/Knots (old) - S.txt)", "[site](https://example.com/x)", "In `web/` (/x/web) use `a [c](d)`"):
            self.assertIn(kept, page)

    def test_a_damaged_index_cannot_point_outside(self):
        for path in ("../secret.md", "13-Archive/../../x.md", "C:/x.md", "00-Topics/x.md"):
            atomic_json(self.root / "operations/vault-archive.json", {"sources": {"src_x": path}, "approved": {}, "files": {}})
            with self.assertRaises(PKVError):
                Originals(self.config).open.source("src_x")

    def test_the_graph_shows_the_archive(self):
        color_graph(Vault(self.config))
        graph = read_json(self.root / "vault/.obsidian/graph.json")
        self.assertTrue(graph["showAttachments"])
        self.assertIn('path:"13-Archive"', [group["query"] for group in graph["colorGroups"]])
        self.assertNotIn("13-Archive", graph["search"])


if __name__ == "__main__":
    unittest.main()
