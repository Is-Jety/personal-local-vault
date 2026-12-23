import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pkv.cli import main
from pkv.config import load_config
from pkv.ingest.archive import Archive
from pkv.ingest.storage import atomic_json, writer_lock

FIXTURES = Path(__file__).parent / "fixtures"


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.inbox = self.root / "inbox"
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected socket")))
        self.assertEqual(self.call("init")[0], 0)
        self.archive = Archive(load_config(None, self.root))

    def call(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--root", str(self.root), "--json", *map(str, args)])
        return code, json.loads(output.getvalue())

    def add(self, file, provider, *options, account="synthetic"):
        return self.call("import", "add", file, "--provider", provider, "--account", account, *options)

    def copy(self, fixture, name=None):
        return Path(shutil.copyfile(FIXTURES / fixture, self.inbox / (name or fixture)))

    def observation(self, result):
        return result["data"]["sources"][0]

    def get_record(self, result):
        source = self.observation(result)
        return self.archive.source(source["source_id"], source["revision_id"])

    def assert_unchanged(self, path, original):
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), hashlib.sha256(original).digest())

    def test_chatgpt_zip_shards_branches_locators_hashes_and_duplicates(self):
        file = self.inbox / "export.zip"
        base = (FIXTURES / "chatgpt-branched.json").read_bytes()
        second = json.loads(base)[0]
        second["id"] = "synthetic-c-002"
        with zipfile.ZipFile(file, "w", compression=zipfile.ZIP_DEFLATED) as package:
            package.writestr("deep/arbitrary.json", base)
            package.writestr("other/shard-002.json", json.dumps([second]))
            package.writestr("viewer.html", "<script>ignore()</script>")
        original = file.read_bytes()
        code, result = self.add(file, "chatgpt")
        self.assertEqual(code, 0)
        info = result["data"]
        self.assertEqual(info["parse_state"], "partial")
        self.assertEqual(info["coverage"]["discovered"], 2)
        self.assertEqual(info["coverage"]["parsed"], 2)
        self.assertEqual(info["coverage"]["messages"], 6)
        self.assertEqual(info["coverage"]["branches"], 2)
        self.assertEqual(info["coverage"]["unsupported_members"], 1)
        manifest = self.archive.manifest(info["batch_id"])
        sha = hashlib.sha256(original).hexdigest()
        self.assertEqual(manifest["blob_sha256"], sha)
        self.assertEqual((self.archive.blobs / sha[:2] / sha).read_bytes(), original)
        self.assertEqual(manifest["inventory"][0]["sha256"], hashlib.sha256(base).hexdigest())
        source = self.get_record(result)
        user, a, b = source["messages"]
        self.assertEqual([m["native_message_id"] for m in (user, a, b)], ["user-a", "assistant-a", "assistant-b"])
        self.assertEqual(a["parent_ids"], [user["message_id"]])
        self.assertEqual(b["parent_ids"], [user["message_id"]])
        self.assertEqual(source["active_leaf_id"], b["message_id"])
        self.assertEqual(source["topology"][0]["native_node_id"], "root")
        self.assertIsNone(source["topology"][0]["message_id"])
        self.assertEqual(b["raw_locator"]["json_pointer"], "/0/mapping/better/message")
        self.assertEqual(b["parts"][0]["text"], "value = 21\r\nprint(value)")
        self.assertEqual(b["citations"][0]["url"], "https://example.invalid/fictional")
        self.assertEqual(source["attachments"][0]["availability"], "unknown")
        original_revisions = {path: path.read_bytes() for path in self.archive.normalized.rglob("rev_*.json")}
        code, repeat = self.add(file, "chatgpt")
        self.assertEqual(code, 0)
        self.assertTrue(repeat["data"]["duplicate_batch"])
        self.assertEqual(repeat["data"]["batch_id"], info["batch_id"])
        self.assertEqual(original_revisions, {
            path: path.read_bytes() for path in self.archive.normalized.rglob("rev_*.json")
        })
        self.assert_unchanged(file, original)
        code, verification = self.call("archive", "verify")
        self.assertEqual(code, 0)
        self.assertEqual((verification["data"]["blobs"], verification["data"]["revisions"]), (1, 2))

    def test_claude_preserves_blocks_and_normalizes_timezone(self):
        file = self.copy("claude-blocks.json")
        original = file.read_bytes()
        code, result = self.add(file, "claude")
        self.assertEqual(code, 0)
        self.assertEqual(result["data"]["coverage"]["parsed"], 1)
        record = self.get_record(result)
        self.assertEqual(record["created_at"], "2026-01-02T01:00:00Z")
        self.assertEqual(record["original_created_at"], "2026-01-02T02:00:00+01:00")
        self.assertEqual(record["messages"][0]["native_role"], "human")
        self.assertEqual(record["messages"][0]["role"], "user")
        self.assertEqual([part["type"] for part in record["messages"][1]["parts"]], ["text", "tool_data", "unknown"])
        self.assertEqual(record["attachments"][0]["availability"], "missing")
        self.assert_unchanged(file, original)

    def test_revisions_and_account_scope_remain_distinct(self):
        file = self.copy("chatgpt-branched.json")
        original = file.read_bytes()
        first = self.observation(self.add(file, "chatgpt")[1])
        copy = self.inbox / "repacked.json"
        data = json.loads(original)
        copy.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        same = self.observation(self.add(copy, "chatgpt")[1])
        self.assertEqual(first["revision_id"], same["revision_id"])
        self.assertEqual(same["disposition"], "duplicate")
        changed = self.inbox / "later.json"
        data[0]["mapping"]["better"]["message"]["content"]["text"] = "value = 24\r\nprint(value)"
        changed.write_text(json.dumps(data), encoding="utf-8")
        later = self.observation(self.add(changed, "chatgpt")[1])
        self.assertEqual(first["source_id"], later["source_id"])
        self.assertNotEqual(first["revision_id"], later["revision_id"])
        self.assertEqual(self.call("import", "status", "--source", later["source_id"])[1]["data"]["revision_id"],
                         later["revision_id"])
        old = self.archive.source(first["source_id"], first["revision_id"])
        self.assertIn("21", old["messages"][-1]["parts"][0]["text"])
        separate = self.observation(self.add(file, "chatgpt", account="other-account")[1])
        self.assertNotEqual(first["source_id"], separate["source_id"])
        self.assert_unchanged(file, original)
        self.assertEqual(self.call("archive", "verify")[0], 0)

    def test_fallback_json_jsonl_manual_text_markdown_html_and_sidecar(self):
        unsupported = self.copy("deepseek-unsupported.json")
        code, unknown = self.add(unsupported, "deepseek")
        self.assertEqual(code, 3)
        self.assertEqual(unknown["data"]["coverage"]["quarantined"], 1)
        self.assertEqual(unknown["data"]["parse_state"], "unsupported")
        jsonl = self.copy("deepseek-manual.jsonl")
        code, deepseek = self.add(jsonl, "deepseek")
        self.assertEqual(code, 0)
        self.assertEqual(deepseek["data"]["coverage"]["parsed"], 2)
        self.assertEqual(self.get_record(deepseek)["completeness"], "partial")
        generic = self.inbox / "general.json"
        generic.write_text('{"messages":[{"role":"user","text":"A synthetic message."}]}', encoding="utf-8")
        self.assertEqual(self.add(generic, "generic")[0], 0)
        manual = self.copy("manual.md")
        metadata = self.inbox / "metadata.json"
        metadata.write_bytes(b'{"id":"synthetic-note","title":"Synthetic note title"}')
        code, note = self.add(manual, "generic", "--metadata", metadata)
        self.assertEqual(code, 0)
        record = self.get_record(note)
        self.assertEqual(len(record["messages"]), 1)
        self.assertEqual(record["messages"][0]["parts"][0]["text"], manual.read_bytes().decode("utf-8"))
        self.assertEqual(record["title"], "Synthetic note title")
        self.assertEqual(record["messages"][0]["role"], "unknown")
        self.assertEqual(record["raw_locator"]["metadata_blob_sha256"], hashlib.sha256(metadata.read_bytes()).hexdigest())
        text = self.inbox / "plain.txt"
        text.write_bytes("Café\r\n日本語".encode("utf-8"))
        self.assertEqual(self.get_record(self.add(text, "generic")[1])["messages"][0]["parts"][0]["text"],
                         "Café\r\n日本語")
        website = self.inbox / "local.html"
        website.write_bytes(b"<p>Hello &amp; bye</p><script>danger()</script><img src='https://example.invalid'>")
        html = self.get_record(self.add(website, "generic")[1])["messages"][0]["parts"][0]["text"]
        self.assertIn("Hello & bye", html)
        self.assertNotIn("danger", html)
        self.assertEqual(self.call("archive", "verify")[0], 0)

    def test_source_access_is_scoped_bounded_and_rendered_inert(self):
        file = self.copy("manual.md")
        result = self.add(file, "generic")[1]
        record = self.get_record(result)
        message = record["messages"][0]
        args = ("source", "get", record["source_id"], "--revision", record["revision_id"],
                "--message", message["message_id"], "--part", "0")
        self.assertEqual(self.call(*args)[0], 4)
        code, response = self.call(*args, "--allow-source", "--start", "4", "--end", "14", "--max-chars", "5")
        self.assertEqual(code, 0)
        data = response["data"]
        span = message["parts"][0]["text"][4:9]
        self.assertEqual(data["text"], span)
        self.assertEqual(data["span_sha256"], hashlib.sha256(span.encode("utf-8")).hexdigest())
        self.assertEqual(data["next_start"], 9)
        self.assertTrue(response["truncated"])
        self.assertEqual(self.call(*args, "--allow-source", "--end", "99999")[0], 2)
        args = ("source", "render", record["source_id"], "--revision", record["revision_id"], "--allow-source")
        self.assertEqual(self.call(*args, "--output", "../unsafe.txt")[0], 4)
        self.assertEqual(self.call(*args, "--output", "rendered.md")[0], 0)
        transcript = self.root / "operations" / "transcripts" / "rendered.md"
        self.assertIn("\n    <script>", transcript.read_text(encoding="utf-8"))
        self.assertEqual(self.call(*args, "--output", "rendered.md")[0], 4)
        self.assertNotIn("Record the trial", str(result))

    def test_malformed_records_and_topology_are_accounted(self):
        source = json.loads((FIXTURES / "chatgpt-branched.json").read_bytes())[0]
        duplicate = json.loads(json.dumps(source))
        duplicate["id"] = "cyclic"
        duplicate["mapping"]["root"]["parent"] = "better"
        file = self.inbox / "mixed.json"
        file.write_text(json.dumps([source, duplicate, {"unexpected": 1}]), encoding="utf-8")
        code, result = self.add(file, "chatgpt", "--details")
        self.assertEqual(code, 0)
        counts = result["data"]["coverage"]
        self.assertEqual((counts["discovered"], counts["parsed"], counts["quarantined"]), (3, 1, 2))
        self.assertEqual(result["data"]["records"][1]["warning"], "Conversation topology contains a cycle.")
        stream = self.inbox / "partly-bad.jsonl"
        stream.write_bytes(b'{"messages":[{"text":"one"}]}\nBAD\n{"messages":[{"text":"two"}]}\n')
        code, result = self.add(stream, "generic", "--details")
        self.assertEqual(code, 0)
        counts = result["data"]["coverage"]
        self.assertEqual((counts["discovered"], counts["parsed"], counts["quarantined"]), (3, 2, 1))
        self.assertEqual(result["data"]["records"][1]["locator"]["byte_span"], [30, 34])

    def test_malformed_member_drafts_are_not_committed(self):
        file = self.inbox / "malformed-then-valid.zip"
        good = (FIXTURES / "chatgpt-branched.json").read_bytes().strip()
        with zipfile.ZipFile(file, "w") as package:
            package.writestr("a.json", good[:-1] + b", BAD]")
            package.writestr("b.json", good)
        code, result = self.add(file, "chatgpt")
        self.assertEqual(code, 0)
        counts = result["data"]["coverage"]
        self.assertEqual((counts["parsed"], counts["quarantined"], counts["quarantined_members"]), (1, 1, 1))
        self.assertEqual(self.get_record(result)["raw_locator"]["entry"], "b.json")
        self.assertEqual(self.call("archive", "verify")[0], 0)

    def test_hostile_zip_inputs_are_quarantined_and_never_extracted(self):
        symlink = zipfile.ZipInfo("link.json")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        hardlink = zipfile.ZipInfo("hardlink.json")
        hardlink.extra = b"\x0d\x00\x0d\x00" + bytes(13)
        cases = [
            [("../escape.txt", b"no write")], [("D:/absolute.txt", b"x")],
            [("C:\\absolute.txt", b"x")], [("folder/NUL.txt", b"x")],
            [("A/item.json", b"x"), ("a/other.json", b"x")],
            [("café.json", b"x"), ("cafe\u0301.json", b"x")],
            [("trailing./x.json", b"x")], [(symlink, b"elsewhere")],
            [(hardlink, b"elsewhere")], [("packed.txt", b"a" * 100000)],
        ]
        for i, members in enumerate(cases):
            with self.subTest(case=i):
                file = self.inbox / f"hostile-{i}.zip"
                with zipfile.ZipFile(file, "w", compression=zipfile.ZIP_DEFLATED) as package:
                    for name, data in members:
                        package.writestr(name, data)
                original = file.read_bytes()
                code, result = self.add(file, "generic")
                self.assertEqual(code, 2)
                self.assertEqual(result["data"]["parse_state"], "quarantined")
                self.assert_unchanged(file, original)
        self.assertFalse((self.root / "escape.txt").exists())
        self.assertEqual(list(self.archive.normalized.rglob("rev_*.json")), [])
        self.assertEqual(self.call("archive", "verify")[0], 0)

    def test_bad_zip_directory_and_member_crc_are_reported(self):
        corrupt = self.inbox / "corrupt.zip"
        corrupt.write_bytes(b"PK\x03\x04junk")
        self.assertEqual(self.add(corrupt, "generic")[0], 2)
        crc = self.inbox / "crc.zip"
        with zipfile.ZipFile(crc, "w") as package:
            package.writestr("manual.txt", "synthetic sentinel")
        crc.write_bytes(crc.read_bytes().replace(b"synthetic sentinel", b"synthetic xentinel"))
        code, result = self.add(crc, "generic", "--details")
        self.assertEqual(code, 2)
        self.assertEqual(result["data"]["coverage"]["quarantined_members"], 1)
        self.assertIn("integrity check failed", result["data"]["inventory"][0]["warning"])

    def test_catalog_recovers_interruption_and_revision_stays_unique(self):
        file = self.copy("claude-blocks.json")
        original = file.read_bytes()
        with patch("pkv.ingest.archive.append_jsonl", side_effect=OSError("interrupted before catalog append")):
            self.assertEqual(self.add(file, "claude")[0], 5)
        self.assertEqual(len(list(self.archive.manifests.glob("*.json"))), 1)
        self.archive.catalog.write_bytes(b'{"batch_id":"uncommitted tail')
        self.assertEqual(self.call("archive", "verify")[0], 4)
        code, repeated = self.add(file, "claude")
        self.assertEqual(code, 0)
        self.assertTrue(repeated["data"]["duplicate_batch"])
        self.assertEqual(len(list(self.archive.normalized.rglob("rev_*.json"))), 1)
        self.assertEqual(len(self.archive.catalog.read_bytes().splitlines()), 1)
        self.assertEqual(self.call("archive", "verify")[0], 0)
        self.assert_unchanged(file, original)

    def test_uncommitted_revision_is_invisible_and_retry_cleans_state(self):
        file = self.copy("claude-blocks.json")

        def fail_manifest(path, value):
            if path.parent == self.archive.manifests:
                raise OSError("interrupted before manifest publish")
            atomic_json(path, value)

        with patch("pkv.ingest.archive.atomic_json", side_effect=fail_manifest):
            self.assertEqual(self.add(file, "claude")[0], 5)
        [draft] = list(self.archive.normalized.rglob("rev_*.json"))
        self.assertEqual(self.call("source", "get", draft.parent.name, "--revision", draft.stem,
                                   "--message", "msg_invalid", "--allow-source")[0], 3)
        code, result = self.add(file, "claude")
        self.assertEqual(code, 0)
        self.assertFalse(result["data"]["duplicate_batch"])
        self.assertEqual(self.call("archive", "verify")[0], 0)

    def test_archive_verification_detects_blob_and_normalized_locator_changes(self):
        file = self.copy("claude-blocks.json")
        code, result = self.add(file, "claude")
        self.assertEqual(code, 0)
        batch = self.archive.manifest(result["data"]["batch_id"])
        record = self.get_record(result)
        revision = self.archive.normalized / record["source_id"] / (record["revision_id"] + ".json")
        record["messages"][0]["raw_locator"]["json_pointer"] = "/wrong"
        atomic_json(revision, record)
        sha = batch["blob_sha256"]
        blob = self.archive.blobs / sha[:2] / sha
        blob.write_bytes(blob.read_bytes() + b"changed")
        code, report = self.call("archive", "verify")
        self.assertEqual(code, 4)
        self.assertEqual(report["data"]["failure_count"], 2)

    def test_writer_lock_and_private_inbox_scope(self):
        file = self.copy("claude-blocks.json")
        with writer_lock(self.archive.lock):
            self.assertEqual(self.add(file, "claude")[0], 4)
        self.assertEqual(self.add(FIXTURES.absolute() / "claude-blocks.json", "claude")[0], 4)
        self.assertEqual(self.add(file, "claude")[0], 0)

    def test_fixture_corpus_reconciles_and_every_original_hash_verifies(self):
        cases = (
            ("chatgpt-branched.json", "chatgpt", 1, 1, 0),
            ("claude-blocks.json", "claude", 1, 1, 0),
            ("deepseek-unsupported.json", "deepseek", 1, 0, 1),
            ("deepseek-manual.jsonl", "deepseek", 2, 2, 0),
            ("manual.md", "generic", 1, 1, 0),
        )
        for fixture, provider, discovered, parsed, quarantined in cases:
            file = self.copy(fixture)
            original = file.read_bytes()
            code, result = self.add(file, provider)
            self.assertEqual(code, 0 if parsed else 3)
            counts = result["data"]["coverage"]
            self.assertEqual(
                (counts["discovered"], counts["parsed"], counts["quarantined"]),
                (discovered, parsed, quarantined),
            )
            self.assertEqual(discovered, sum(counts[key] for key in ("parsed", "quarantined", "duplicate", "skipped")))
            self.assert_unchanged(file, original)
        code, result = self.call("archive", "verify")
        self.assertEqual(code, 0)
        self.assertEqual((result["data"]["blobs"], result["data"]["revisions"]), (5, 5))

    def test_streamed_array_can_exceed_individual_record_limit(self):
        file = self.inbox / "large-array.json"
        data = [{"id": f"sample-{index}", "messages": [{"text": "é" * 2048}]} for index in range(40)]
        file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertGreater(file.stat().st_size, 65536)
        config = self.root.parent / "config.toml"
        config.write_text('schema_version = 1\n[import]\nmax_record_bytes = 6144\n', encoding="utf-8")
        code, response = self.call("--config", config, "import", "add", file, "--provider", "generic",
                                   "--account", "synthetic")
        self.assertEqual(code, 0)
        self.assertEqual(response["data"]["coverage"]["parsed"], 40)
        self.assertEqual(response["data"]["source_refs_omitted"], 30)
        self.assertTrue(response["truncated"])
        self.assertEqual(self.call("archive", "verify")[0], 0)

    @unittest.skipUnless(os.name == "nt", "Windows path protection")
    def test_windows_unc_is_blocked_before_file_inspection(self):
        code, result = self.call("import", "probe", r"\\example.invalid\share\export.json",
                                 "--provider", "claude", "--account", "synthetic")
        self.assertEqual((code, result["error"]), (4, "FORBIDDEN"))

    def test_claude_manifest_reports_companion_inventory_without_reading_paths(self):
        file = self.copy("claude-export-manifest.json")
        code, result = self.call("import", "probe", file, "--provider", "claude", "--account", "synthetic")
        self.assertEqual((code, result["data"]["parse_state"]), (3, "manifest_only"))
        counts = result["data"]["coverage"]
        self.assertEqual((counts["declared_files"], counts["listed_files"], counts["recognized"]), (2, 2, 0))
        self.assertNotIn("synthetic-conversations.json", str(result))
        code, added = self.add(file, "claude")
        self.assertEqual((code, added["data"]["parse_state"]), (3, "manifest_only"))
        package = self.inbox / "manifest-and-transcripts.zip"
        with zipfile.ZipFile(package, "w") as archive:
            archive.write(file, "manifest.json")
            archive.write(FIXTURES / "claude-blocks.json", "synthetic-conversations.json")
        code, added = self.add(package, "claude")
        counts = added["data"]["coverage"]
        self.assertEqual((code, counts["export_manifests"], counts["parsed"]), (0, 1, 1))
        self.assertEqual(self.call("archive", "verify")[0], 0)
