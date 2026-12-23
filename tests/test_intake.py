import contextlib
import io
import json
import re
import shutil
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pkv import intake
from pkv.cli import main
from pkv.config import load_config
from pkv.errors import PKVError
from pkv.index.search import get_note, search
from pkv.layout import INTAKE_RULES
from pkv.originals import agent_text
from pkv.providers.inference import Capabilities, ExtractionResult, ProviderError
from pkv.redact import redact
from pkv.vault.service import Vault

FIXTURES = Path(__file__).resolve().parent / "fixtures"
KEY = "sk-" + "Fake0" * 6
PRIVATE = f"""# Zephyr plan

The zephyr kite needs a carbon spar. Mail pat@example.com or call (555) 010-4477.
password: Tangerine-42!
API key {KEY}
Ship it to 12 Imaginary Lane. The 12 Imaginary Lane gate is blue.
"""


class FakeModel:
    """Answers both the summary request and the privacy check."""

    def __init__(self, findings=(), error=None):
        self.findings, self.error, self.seen = findings, error, []

    def capabilities(self):
        return Capabilities("fake", "synthetic", "f" * 64, 1, "none", "test", 32768, "fake-1")

    def check_ready(self):
        if self.error == "offline":
            raise PKVError("BACKEND_UNAVAILABLE", "offline")

    def extract(self, messages, schema, limits):
        content = messages[-1]["content"]
        self.seen.append(content)
        if self.error:
            raise ProviderError("runtime_timeout")
        if "findings" in schema["properties"]:
            return ExtractionResult(json.dumps({"findings": list(self.findings)}), 1, 1, 0.1)
        lines = re.findall(r"^\[(\d+)\] \w+: (.*(?:\n(?!\[\d+\]).*)*)", content, re.M)
        return ExtractionResult(json.dumps({"topics": [{
            "title": "Zephyr Kite", "summary": "A synthetic summary of the source text.",
            "sections": [{"heading": "Details", "paragraphs": [
                {"text": "The source says this: " + " ".join(text.split()), "cites": [int(number)]} for number, text in lines]}],
        }]}), 1, 1, 0.1)


class PassResultTests(unittest.TestCase):
    def test_test_results_are_not_passwords(self):
        for text in ("Pass: 143.2 FPS average", "| Pass | 16.666 ms", "Pass: gather is done", "pass = everything"):
            self.assertEqual(redact(text)[0], text)
        for text in ("pass: tr0ubador", "password: Tangerine", "pass=hunter22"):
            self.assertIn("password removed", redact(text)[0])


class RedactionTests(unittest.TestCase):
    def test_fixed_rules_remove_sensitive_details(self):
        samples = {
            "email": ("write to Pat.O+x@mail.example.co.uk today", "Pat.O"),
            "phone": ("ring +44 20 7946 0958 or 555-010-4477", "7946"),
            "password": ("my password is Hunter22 ok", "Hunter22"),
            "password2": ("PIN: 4821", "4821"),
            "password3": ('"client_secret": "abcd-efgh-9"', "abcd-efgh-9"),
            "key": (f"use {KEY} now", KEY),
            "token": ("Authorization: Bearer abcdefghijklmnop1234", "abcdefghijklmnop1234"),
            "login": ("postgres://admin:s3cretpw@db.example.com/x", "s3cretpw"),
            "card": ("card 4111 1111 1111 1111 exp", "4111 1111"),
            "username": ("The controller login is gardenadmin and it works", "gardenadmin"),
            "username2": ("Portal credentials: username harbor_kit, pw x", "harbor_kit"),
            "sort code": ("Sort code 20-45-81, then more", "20-45-81"),
            "account": ("Supplier account number GH-0093-4471.", "0093"),
            "id": ("SSN 078-05-1120", "078-05-1120"),
            "pem": ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----", "MIIabc"),
        }
        for name, (text, secret) in samples.items():
            with self.subTest(name):
                clean, counts = redact(text)
                self.assertNotIn(secret, clean)
                self.assertTrue(counts)
                self.assertEqual(redact(clean)[0], clean)

    def test_ordinary_text_is_kept(self):
        for text in (
            "Met on 2026-12-22 at 10:30, spent $1,250.00 on part 4821.",
            "The password is required before sync. Reset the password in settings.",
            "Version 1.16.2, ISBN 978-3-16-148410-0, id 3f2b8c1a-1111-2222-3333-444455556666.",
            "Keep the secret of good bread: slow proofing.",
            "The login is broken and the username field is empty.",
            "Take that into account 100 times. The username must be short.",
        ):
            with self.subTest(text):
                self.assertEqual(redact(text)[0], text)

    def test_agent_text_drops_archive_references(self):
        body = (
            "- Archive batch: `batch_x`\n- [View original](file:///C:/p/archive/originals/ab.txt)\n"
            "see file:///C:/x/y.txt and C:\\p\\archive\\originals\\ab.txt\n"
            "- [Source card src_1](../10-Sources/secret-title--1.md)\nKeep [this](../03-Ideas/a.md)."
        )
        clean = agent_text(body)
        for hidden in ("file:", "originals", "batch_x", "secret-title", "View original"):
            self.assertNotIn(hidden, clean)
        self.assertIn("Source card src_1", clean)
        self.assertIn("Keep [this](../03-Ideas/a.md).", clean)


class IntakeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        self.assertEqual(self.call("init")[0], 0)
        self.config = load_config(None, self.root)
        self.shared = self.root / "intake" / "Shared Intake"
        self.private = self.root / "intake" / "Private Intake"

    def call(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--root", str(self.root), "--json", *map(str, args)])
        return code, json.loads(output.getvalue())

    def find(self, query, cloud):
        data, *_ = search(Vault(self.config), query=query, kind=None, scope="vault", limit=10, cursor=None,
                          explain=False, verify_live=True, cloud=cloud)
        return data["results"]

    def read(self, identity, cloud=False):
        return get_note(Vault(self.config), identity, 8000, None, verify_live=True, cloud=cloud)[0]["body"]

    def vault_text(self):
        return "\n".join(
            path.name + path.read_text(encoding="utf-8") for path in (self.root / "vault").rglob("*") if path.is_file()
        )

    def draft_private(self, findings=({"kind": "address", "text": "12 Imaginary Lane"},)):
        (self.private / "pat zephyr secret.md").write_text(PRIVATE, encoding="utf-8")
        self.model = FakeModel(findings)
        result = intake.process(self.config, "private", model=self.model)
        self.assertEqual(result["left_in_intake"], 0, result)
        return result["results"][0]

    def test_init_creates_labelled_folders(self):
        self.assertIn("LOCAL MODELS ONLY", (self.private / INTAKE_RULES).read_text(encoding="utf-8"))
        self.assertEqual(self.call("intake", "status")[1]["data"],
                         {"shared_waiting": 0, "private_waiting": 0, "drafts_waiting_for_review": []})

    def test_shared_file_becomes_a_note_with_its_cleaned_original_in_the_vault(self):
        source = self.shared / "kites.md"
        raw = b"Kites need wind. Contact kim@example.com.\n"
        source.write_bytes(raw)
        code, result = self.call("intake", "process", "--zone", "shared", source, "--type", "idea", "--title", "Kite idea")
        self.assertEqual(code, 0, result)
        self.assertFalse(source.exists())
        blobs = [path.read_bytes() for path in (self.root / "archive/blobs/sha256").rglob("*") if path.is_file()]
        self.assertEqual(blobs, [raw])
        self.assertNotIn("kim@example.com", self.vault_text())

        [note] = [hit for hit in self.find("wind", cloud=True) if hit["kind"] == "idea"]
        text = (self.root / "vault" / note["path"]).read_text(encoding="utf-8")
        original = self.root / "vault/13-Archive/Documents/Kite idea.md"
        self.assertIn("[View original](../13-Archive/Documents/Kite%20idea.md)", text)
        self.assertIn("Kites need wind", original.read_text(encoding="utf-8"))
        for body in (self.read(note["id"], cloud=True), *(self.read(hit["id"]) for hit in self.find("kites", cloud=False))):
            self.assertNotIn("file:", body)
            self.assertNotIn("originals", body)
            self.assertNotIn("batch_", body)
        self.assertEqual(self.call("validate")[0], 0)
        self.assertTrue(self.call("archive", "verify")[1]["data"]["intact"])

        # The same bytes dropped in again leave one note.
        source.write_bytes(raw)
        code, again = self.call("intake", "process", "--zone", "shared")
        self.assertEqual((code, again["data"]["results"][0]["id"]), (0, note["id"]))
        self.assertFalse(source.exists())

    def test_prepared_shared_note_is_used(self):
        (self.shared / "long.txt").write_text("A long rambling original.", encoding="utf-8")
        prepared = self.shared / "long.note.md"
        prepared.write_text("Short summary by a helper.", encoding="utf-8")
        code, result = self.call("intake", "process", "--zone", "shared", "--title", "Summary", "--note", prepared)
        self.assertEqual(code, 0, result)
        body = self.read(result["data"]["results"][0]["id"], cloud=True)
        self.assertIn("Short summary", body)
        self.assertNotIn("rambling", body)
        self.assertEqual([path.name for path in self.shared.iterdir()], [INTAKE_RULES])

    def test_private_file_waits_for_the_owner_then_opens_to_cloud_models(self):
        result = self.draft_private()
        self.assertEqual(result["state"], "draft_waiting_for_review")
        self.assertEqual([path.name for path in self.private.iterdir()], [INTAKE_RULES])
        self.assertNotIn(KEY, "".join(self.model.seen))
        draft, = (self.root / "operations/review").glob("*.md")
        self.assertEqual(draft.name, f"Zephyr Kite ({result['draft']}).md")
        text = draft.read_text(encoding="utf-8")
        secrets = ("pat@example.com", "010-4477", "Tangerine", KEY, "Imaginary Lane")
        for secret in secrets:
            self.assertNotIn(secret, text)
        self.assertIn("carbon spar", text)
        # Nothing about the content is in the vault before approval.
        self.assertNotIn("zephyr", self.vault_text().casefold())

        draft.write_text(text.replace("# Zephyr Kite", "# Kite with carbon spar") + "\nMy own line. Call 555-010-4477.\n", encoding="utf-8")
        code, added = self.call("intake", "approve", result["draft"])
        self.assertEqual(code, 0, added)
        for secret in (*secrets, "pat zephyr"):
            self.assertNotIn(secret, self.vault_text())
        hit, = self.find("carbon spar", cloud=True)
        self.assertEqual((hit["id"], hit["title"]), (added["data"]["added"][0], "Kite with carbon spar"))
        body = self.read(hit["id"], cloud=True)
        self.assertIn("My own line", body)
        for hidden in ("file:", "originals", "10-Sources"):
            self.assertNotIn(hidden, body)
        self.assertEqual(self.find("private original", cloud=True), [])
        self.assertEqual(self.call("intake", "status")[1]["data"]["drafts_waiting_for_review"], [])
        self.assertEqual(self.call("validate")[0], 0)

        self.assertEqual(self.call("note", "hide", hit["id"])[0], 0)
        self.assertEqual((self.find("carbon spar", cloud=True), len(self.find("carbon spar", cloud=False))), ([], 1))
        self.assertEqual(self.call("note", "show", hit["id"])[0], 0)
        self.assertEqual(len(self.find("carbon spar", cloud=True)), 1)

    def test_owner_can_hide_or_discard_drafts(self):
        code, added = self.call("intake", "approve", self.draft_private()["draft"], "--hide")
        self.assertEqual(code, 0, added)
        self.assertEqual(self.find("carbon spar", cloud=True), [])
        self.assertEqual(len(self.find("carbon spar", cloud=False)), 1)
        (self.private / "other.txt").write_text("Another quiet plan.", encoding="utf-8")
        draft = intake.process(self.config, "private", model=FakeModel())["results"][0]["draft"]
        self.assertEqual(self.call("intake", "discard", draft)[0], 0)
        self.assertEqual(self.find("quiet plan", cloud=False), [])
        self.assertEqual(self.call("archive", "verify")[1]["data"]["blobs"], 2)

    def test_private_file_stays_put_without_a_working_local_model(self):
        source = self.private / "secret name.txt"
        source.write_text("Quiet plan.", encoding="utf-8")
        for model in (None, FakeModel(error="offline"), FakeModel(error="timeout")):
            result = intake.process(self.config, "private", model=model)
            self.assertEqual(result["left_in_intake"], 1)
            self.assertNotIn("secret name", json.dumps(result))
            self.assertTrue(source.exists())
            self.assertEqual(intake.status(self.config)["drafts_waiting_for_review"], [])
        code, result = self.call("intake", "process", "--zone", "private")
        self.assertEqual((code, result["error"]), (5, "BACKEND_UNAVAILABLE"))

    def test_unmatched_model_finding_asks_for_closer_review(self):
        self.assertTrue(self.draft_private([{"kind": "address", "text": "text that is not there"}])["needs_closer_review"])

    def test_private_export_keeps_conversations_from_cloud(self):
        shutil.copyfile(FIXTURES / "claude-blocks.json", self.private / "export.json")
        code, result = self.call("intake", "process", "--zone", "private", "--provider", "claude", "--account", "own-claude")
        self.assertEqual(code, 0, result)
        self.assertEqual(result["data"]["results"][0]["state"], "archived")
        self.assertEqual(len(self.find("Fictional mosaic", cloud=False)), 1)
        self.assertEqual(self.find("Fictional mosaic", cloud=True), [])
        card = next((self.root / "vault/10-Sources").glob("*.md")).read_text(encoding="utf-8")
        self.assertIn("[View original](file:///", card)

    def test_zones_cannot_be_crossed(self):
        source = self.private / "a.txt"
        source.write_text("Quiet plan.", encoding="utf-8")
        self.assertEqual(self.call("intake", "process", "--zone", "shared", source)[1]["error"], "FORBIDDEN")
        self.assertEqual(
            self.call("intake", "process", "--zone", "private", "--account", "shared-intake")[1]["error"], "FORBIDDEN")
        self.assertEqual(
            self.call("import", "add", source, "--provider", "generic", "--account", "shared-intake")[1]["error"], "FORBIDDEN")
        self.assertTrue(source.exists())

    def test_clear_inbox_removes_only_archived_bytes(self):
        inbox = self.root / "inbox"
        shutil.copyfile(FIXTURES / "claude-blocks.json", inbox / "a.json")
        self.assertEqual(self.call("import", "add", inbox / "a.json", "--provider", "claude", "--account", "x")[0], 0)
        (inbox / "b.txt").write_text("never archived", encoding="utf-8")
        self.assertEqual(self.call("intake", "clear-inbox")[1]["data"],
                         {"moved_to_archive": 1, "kept_because_not_archived": 1})
        self.assertEqual([path.name for path in inbox.iterdir()], ["b.txt"])

    def test_file_is_kept_when_the_archive_copy_is_damaged(self):
        source = self.shared / "a.txt"
        source.write_text("Quiet plan.", encoding="utf-8")
        with patch("pkv.intake.check_file", return_value=False):
            result = intake.process(self.config, "shared")
        self.assertEqual(result["left_in_intake"], 1)
        self.assertTrue(source.exists())


if __name__ == "__main__":
    unittest.main()
