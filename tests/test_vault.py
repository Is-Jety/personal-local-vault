import contextlib
import importlib.util
import io
import json
import shutil
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pkv.cli import main
from pkv.errors import PKVError

FIXTURES = Path(__file__).parent / "fixtures"


@unittest.skipUnless(importlib.util.find_spec("yaml"), "Vault tests require the pinned PyYAML dependency")
class VaultTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "private"
        self.enterContext(patch.object(socket, "socket", side_effect=AssertionError("unexpected network")))
        self.assertEqual(self.call("init")[0], 0)
        self.vault = self.root / "vault"

    def call(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--root", str(self.root), "--json", *map(str, args)])
        return code, json.loads(output.getvalue())

    def add_fixture(self, name="claude-blocks.json", transform=None):
        fixture = FIXTURES / name
        destination = self.root / "inbox" / name
        if transform is None:
            shutil.copyfile(fixture, destination)
        else:
            data = json.loads(fixture.read_bytes())
            transform(data)
            destination.write_text(json.dumps(data), encoding="utf-8")
        code, result = self.call("import", "add", destination, "--provider", "claude", "--account", "fixture")
        self.assertEqual(code, 0, result)
        return result["data"]["sources"][0]

    def reindex(self, source=False):
        args = ("--source-provider", "claude", "--source-account", "fixture") if source else ()
        code, result = self.call("reindex", *args)
        self.assertEqual(code, 0, result)
        return result["data"]

    def test_source_cards_and_separate_search_validate_and_rebuild(self):
        ref = self.add_fixture()
        first = self.reindex(source=True)
        self.assertEqual(first["source_cards"], 1)
        self.assertGreaterEqual(first["generated_links"], 10)
        self.assertGreater(first["owner_source"]["row_count"], 0)
        plugins = self.vault / ".obsidian" / "core-plugins.json"
        self.assertFalse(json.loads(plugins.read_bytes())["sync"])
        self.assertFalse(json.loads(plugins.read_bytes())["publish"])
        self.assertEqual(self.call("search", "three blue tiles")[1]["data"]["results"], [])
        code, result = self.call("search", "three blue tiles", "--scope", "source")
        self.assertEqual(code, 0, result)
        [hit] = result["data"]["results"]
        self.assertEqual(hit["id"], ref["source_id"])
        self.assertEqual(hit["revision_id"], ref["revision_id"])
        self.assertTrue(hit["message_id"].startswith("msg_"))
        self.assertEqual(hit["part_index"], 0)
        self.assertIn("three blue tiles", hit["snippet"])
        code, card = self.call("get", ref["source_id"])
        self.assertEqual(code, 0, card)
        self.assertNotIn("three blue tiles", card["data"]["body"])
        self.assertTrue((self.vault / card["data"]["path"]).is_file())
        self.assertEqual(self.call("search", ref["source_id"])[1]["data"]["results"][0]["id"], ref["source_id"])
        code, report = self.call("validate", "--owner-source")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["data"]["generated_links_checked"], first["generated_links"])
        again = self.reindex(source=True)
        self.assertEqual(again["files_changed"], 0)
        self.assertEqual(first["vault"]["index_revision"], again["vault"]["index_revision"])
        self.assertEqual(first["owner_source"]["index_revision"], again["owner_source"]["index_revision"])

    def test_manual_notes_aliases_links_restricted_scope_and_owner_edits(self):
        ref = self.add_fixture()
        self.reindex()
        inbox = self.vault / "11-Inbox" / "draft.md"
        original = b"Local trial decision.\r\nKeep this unmodified."
        inbox.write_bytes(original)
        code, added = self.call(
            "note", "add", "--file", inbox, "--type", "decision", "--title", "Tile color",
            "--alias", "Mosaic palette", "--tag", "decor", "--source", ref["source_id"],
        )
        self.assertEqual(code, 0, added)
        new = added["data"]
        self.assertEqual(inbox.read_bytes(), original)
        self.assertEqual(self.call("search", "Mosaic palette")[1]["error"], "STALE_INDEX")
        self.reindex()
        self.assertEqual(self.call("search", "Mosaic palette")[1]["data"]["results"][0]["id"], new["id"])
        actual = self.vault / new["path"]
        raw = actual.read_bytes().replace(b"Tile color", b"New tile color")
        actual.write_bytes(raw)
        self.reindex()
        self.assertEqual(actual.read_bytes(), raw)
        self.assertEqual(self.call("get", new["id"])[1]["data"]["title"], "New tile color")
        self.assertTrue((self.vault / "09-Indexes" / "Topics.md").read_text(encoding="utf-8").find("decor") > 0)
        code, restricted = self.call(
            "note", "add", "--file", inbox, "--type", "idea", "--title", "Restricted sample",
            "--sensitivity", "restricted",
        )
        self.assertEqual(code, 0, restricted)
        self.reindex()
        self.assertEqual(self.call("get", restricted["data"]["id"])[0], 3)
        self.assertEqual(self.call("search", "Restricted sample")[1]["data"]["results"], [])
        self.assertEqual(self.call("validate")[0], 0)

    def test_preserve_owner_section_and_fail_on_generated_edits(self):
        ref = self.add_fixture()
        self.reindex()
        card = self.vault / self.call("get", ref["source_id"])[1]["data"]["path"]
        previous = card.read_bytes()
        card.write_bytes(previous + b"\nKeep this owner note.\r\n")
        self.reindex()
        self.assertTrue(card.read_bytes().endswith(b"\nKeep this owner note.\r\n"))
        self.assertEqual(self.call("validate")[0], 0)
        root_index = self.vault / "INDEX.md"
        root_index.write_bytes(root_index.read_bytes() + b"\nOwner added navigation\n")
        altered = root_index.read_bytes()
        code, error = self.call("reindex")
        self.assertEqual((code, error["error"]), (4, "CONFLICT"))
        self.assertEqual(root_index.read_bytes(), altered)

    def test_literal_fts_pagination_secrets_and_archive_staleness(self):
        def add_text(rows):
            message = rows[0]["chat_messages"][0]
            message["text"] = "Neutral mosaic sk-ant-abcdefghijklmnopqrstuv"
            rows[0]["chat_messages"][1]["content"][0]["text"] = "Neutral mosaic notes."

        self.add_fixture(transform=add_text)
        self.reindex(source=True)
        first = self.call("search", "Neutral mosaic", "--scope", "source", "--limit", "1")[1]
        self.assertTrue(first["truncated"])
        self.assertNotIn("sk-ant-abcdefghijklmnopqrstuv", str(first))
        cursor = first["next_cursor"]
        code, second = self.call("search", "Neutral mosaic", "--scope", "source", "--limit", "1", "--cursor", cursor)
        self.assertEqual(code, 0, second)
        self.assertNotEqual(first["data"]["results"][0]["message_id"], second["data"]["results"][0]["message_id"])
        self.assertEqual(self.call("search", "different", "--scope", "source", "--limit", "1", "--cursor", cursor)[0], 2)
        self.assertEqual(self.call("search", '"mosaic" OR "neutral"', "--scope", "source")[1]["data"]["results"], [])

        def revise(rows):
            rows[0]["chat_messages"][0]["text"] = "A changed snapshot for tests."

        ref = self.add_fixture(transform=revise)
        code, error = self.call("search", "mosaic", "--scope", "source")
        self.assertEqual((code, error["error"]), (4, "STALE_INDEX"))
        self.reindex(source=True)
        hit = self.call("search", "changed snapshot", "--scope", "source")[1]["data"]["results"][0]
        self.assertEqual(hit["revision_id"], ref["revision_id"])
        self.assertEqual(self.call("validate", "--owner-source")[0], 0)

    def test_unsafe_or_duplicate_yaml_properties_fail_closed(self):
        from pkv.vault.markdown import parse_note

        for header in (
            "title: !!python/object/apply:os.getcwd []",
            "title: One\ntitle: Two",
            "title: &x One\naliases: [*x]",
        ):
            with self.subTest(header=header):
                with self.assertRaises(PKVError):
                    parse_note(f"---\n{header}\n---\n# Test\n")

    def test_obsidian_offline_policy_preserves_unrelated_local_settings(self):
        self.reindex()
        plugins = self.vault / ".obsidian" / "core-plugins.json"
        plugins.write_text('{"backlink": true, "graph": false, "sync": true, "publish": true}', encoding="utf-8")
        code, report = self.call("validate")
        self.assertEqual(code, 4)
        self.assertEqual(report["data"]["issues"], {"obsidian_remote_plugins_enabled": 1})
        self.reindex()
        self.assertEqual(json.loads(plugins.read_bytes()),
                         {"backlink": True, "graph": False, "sync": False, "publish": False})
        self.assertEqual(self.call("validate")[0], 0)
