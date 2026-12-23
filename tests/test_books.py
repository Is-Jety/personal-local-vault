import io
import os
import socket
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pkv import organize, share, sorting
from pkv.books import library, pages
from pkv.config import load_config
from pkv.errors import PKVError
from pkv.layout import initialize
from pkv.vault.service import Vault


def pdf(*texts, picture=False):
    """Build a small PDF by hand. A page without text gets a drawn box, like a scan."""
    objects, kids = [], []
    for text in texts:
        stream = (f"BT /F1 12 Tf 40 700 Td ({text}) Tj ET" if text else "0 0 1 rg 50 50 200 200 re f").encode("latin-1")
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(len(objects) + 1 + 3)
        objects.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents %d 0 R /Resources << /Font << /F1 3 0 R >> >> >>" % (len(objects) + 3))
    head = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(kids), b" ".join(b"%d 0 R" % kid for kid in kids)),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, places = io.BytesIO(b""), []
    out.write(b"%PDF-1.4\n")
    for number, body in enumerate([*head, *objects], 1):
        places.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    start = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(places) + 1) + b"".join(b"%010d 00000 n \n" % place for place in places))
    out.write(b"trailer << /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(places) + 1, start))
    return out.getvalue()


def epub():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as package:
        package.writestr("META-INF/container.xml", '<container xmlns="u"><rootfiles><rootfile full-path="O/b.opf"/></rootfiles></container>')
        package.writestr("O/b.opf", '<package xmlns="o" xmlns:dc="d"><metadata><dc:title>Kite Knots</dc:title><dc:creator>Ann Reef</dc:creator></metadata>'
                         '<manifest><item id="a" href="a.xhtml"/><item id="z" href="z%20z.xhtml"/></manifest>'
                         '<spine><itemref idref="z"/><itemref idref="a"/></spine></package>')
        package.writestr("O/a.xhtml", "<html><head><title>x</title></head><body><h1>Second</h1><p>Tie &amp; pull.</p></body></html>")
        package.writestr("O/z z.xhtml", "<html><body><h1>First</h1><p>About bowlines.</p><script>bad()</script></body></html>")
    return data.getvalue()


class BookTests(unittest.TestCase):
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
        path.write_bytes(data)

    def test_books_are_read_searched_and_given_a_page(self):
        self.drop("Books/Kite Building by Pat Spar (books.example.org).pdf", pdf("Carbon spars bend less.", "", "Tails add drag."))
        self.drop("Books/knots.epub", epub())
        self.drop("Books/Sail Set/list.txt", b"Parts\\one.pdf \r\nParts\\two.pdf\r\n")
        self.drop("Books/Sail Set/Parts/two.pdf", pdf("Second part about reefing."))
        self.drop("Books/Sail Set/Parts/one.pdf", pdf("First part about masts.", "More masts."))
        with patch.object(pages, "_recognize", side_effect=AssertionError), \
                patch.object(pages.read_pdf, "__kwdefaults__", {"recognize": lambda path, numbers: {number: "Recognized wind table" for number in numbers}}):
            result = sorting.sort(self.config)
        self.assertEqual((result["sorted"], result["left_in_shared_intake"]), ({"books": 3}, []))
        self.assertEqual([path.name for path in self.folder.rglob("*")], ["AGENTS.md"])
        books = {row["title"]: row for row in library.list_books(self.vault, True)["books"]}
        self.assertEqual({(row["title"], row["author"], row["pages"], row["recognized_pages"]) for row in books.values()},
                         {("Kite Building", "Pat Spar", 3, 1), ("knots", "Ann Reef", 2, 0), ("Sail Set", "", 3, 0)})
        fixed = library.rename(self.config, books["knots"]["book"], "Kite Knots", "Ann Reef")
        self.assertEqual(fixed["title"], "Kite Knots")
        self.assertEqual(library._name("Ropes by Al Dock (eds.) (books.example.org)", {"title": "", "author": ""}), ("Ropes", "Al Dock"))
        kite, sail = books["Kite Building"]["book"], books["Sail Set"]["book"]
        text = library.read(self.vault, True, kite, 2)
        self.assertIn("===== PAGE 2 =====\n\nRecognized wind table", text["text"])
        self.assertIsNone(text["next_page"])
        self.assertEqual(library.read(self.vault, True, sail)["text"].count("masts"), 2)
        self.assertEqual([(row["title"], row["page"]) for row in library.search(self.vault, True, "reef")["results"]], [("Sail Set", 3)])
        self.assertIn("About bowlines.", library.read(self.vault, True, books["knots"]["book"])["text"])
        self.assertNotIn("bad()", library.read(self.vault, True, books["knots"]["book"])["text"])
        self.assertTrue(library.picture(self.vault, sail, 3).startswith(b"\x89PNG"))
        # Books are read in the library, so they do not wait among the files to summarize.
        self.assertEqual(share.conversations(self.vault)["total"], 0)

        def save(**values):
            return library.save_page(self.vault, True, kite, **{"title": "Kite Building", "body": "How spars bend (p. 1).", **values})

        with self.assertRaises(PKVError):
            save(chapter=True)
        main = save()
        for bad in ({}, {"body": "x" * 30_001, "chapter": True}, {"body": "## Figures", "chapter": True}):
            with self.assertRaises(PKVError):
                save(**bad)
        chapter = save(title="Tails", body=f"Drag. Part of [the book]({main['id']}).", chapter=True)
        self.assertTrue((self.root / "vault/12-Books/Kite Building/Tails/Tails.md").is_file())
        self.assertEqual(library.add_figure(self.vault, True, main["id"], page=2, caption="A blue box", box=[0, 50, 50, 100])["figures"], 1)
        page = (self.root / "vault/12-Books/Kite Building/Kite Building.md").read_text(encoding="utf-8")
        self.assertRegex(page, r"!\[Page 2\]\(figures/b\d+-p0002-\w+\.png\)")
        self.assertRegex(page, r"\[Open the book\]\(\.\./\.\./13-Archive/Books/[^)]+\.pdf\)")
        read = organize.read_note(self.vault, True, main["id"])
        self.assertEqual((read["body"], read["revision"]), ("How spars bend (p. 1).", 2))
        save(page_id=main["id"], revision=2, body="How spars bend and break (p. 1).")
        self.assertIn("figures/", (self.root / "vault/12-Books/Kite Building/Kite Building.md").read_text(encoding="utf-8"))
        row = next(row for row in library.list_books(self.vault, True)["books"] if row["book"] == kite)
        self.assertEqual((row["page_id"], row["vault_pages"]), (main["id"], 2))
        self.assertIn("Kite Building", (self.root / "vault/09-Indexes/Books.md").read_text(encoding="utf-8"))
        self.assertIn(chapter["id"], str(organize._notes(self.vault, True)[1].keys()))
        unread = ["13-Archive/Books/Sail Set/one.pdf", "13-Archive/Books/Sail Set/two.pdf", "13-Archive/Books/knots.epub"]
        check = self.vault.graph_check()
        self.assertEqual((check["pages_with_broken_links"], list(check["unlinked_files"])), ([], unread))
        folder = self.root / "vault/12-Books/Kite Building"
        next((folder / "figures").iterdir()).rename(folder / "loose.png")
        check = self.vault.graph_check()
        self.assertEqual(check["pages_with_broken_links"], ["12-Books/Kite Building/Kite Building.md"])
        self.assertEqual(list(check["unlinked_files"]), ["12-Books/Kite Building/loose.png", *unread])
        self.assertTrue(self.vault.validate()["valid"])
        self.assertTrue(self.vault.archive.verify()["intact"])

    def test_a_short_pdf_becomes_a_document(self):
        self.drop("letter.pdf", pdf("Dear kite club."))
        self.drop("damaged.pdf", b"%PDF-1.4 nothing here")
        result = sorting.sort(self.config)
        self.assertEqual((result["sorted"], len(result["left_in_shared_intake"])), ({"documents": 1}, 1))
        row, = share.conversations(self.vault)["conversations"]
        self.assertIn("Dear kite club.", share.read_conversation(self.vault, True, row["code"])["text"])
        share.save_summary(self.vault, True, row["code"], title="Letter to the kite club", body="A greeting.")
        note = next(note for note in self.vault.read_registered() if note["properties"]["type"] == "summary")
        self.assertIn("[View original](../13-Archive/Documents/letter.pdf)", note["body"])
        self.assertRegex(note["body"], r"\[View text\]\(\.\./13-Archive/Documents/[^)]+letter\.md\)")
        self.assertIn("Dear kite club.", share.read_original(self.vault, True, note["properties"]["id"])["text"])

    def test_a_pdf_with_a_sensitive_detail_stays_out_of_the_vault(self):
        self.drop("letter.pdf", pdf("Write to ann@example.com"))
        sorting.sort(self.config)
        row, = share.conversations(self.vault)["conversations"]
        share.save_summary(self.vault, True, row["code"], title="Letter", body="An address.")
        note = next(note for note in self.vault.read_registered() if note["properties"]["type"] == "summary")
        self.assertRegex(note["body"], r"\[View original\]\(file:[^)]+\.pdf\)")
        self.assertEqual([path.suffix for path in (self.root / "vault/13-Archive").rglob("*") if path.is_file()], [".md"])
        self.assertNotIn("ann@", share.read_original(self.vault, True, note["properties"]["id"])["text"])
        self.assertTrue(self.vault.validate()["valid"])

    @unittest.skipUnless(os.name == "nt", "Uses the text recognition built into Windows")
    def test_windows_reads_a_scanned_page(self):
        path = self.root / "scan.pdf"
        path.write_bytes(pdf("Carbon spars bend less than wood."))
        self.assertIn("bend less", pages._recognize(path, [0])[0])


if __name__ == "__main__":
    unittest.main()
