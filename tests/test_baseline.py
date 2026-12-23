import contextlib
import io
import json
import socket
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from pkv.cli import main

FIXTURES = Path(__file__).parent / "fixtures"


class BaselineTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp) / "private"

    def call(self, *args, config=None):
        command = ["--json"]
        command += ["--root", str(self.root)] if config is None else ["--config", str(config)]
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main([*command, *map(str, args)])
        return code, json.loads(output.getvalue())

    def test_doctor_and_init_without_network(self):
        with patch.object(socket, "socket", side_effect=AssertionError("unexpected network access")):
            code, result = self.call("doctor")
            self.assertEqual(code, 0)
            self.assertTrue(result["data"]["offline"])
            self.assertIsInstance(result["data"]["fts5"], bool)
            self.assertEqual(self.call("init")[0], 0)
            self.assertTrue((self.root / "archive" / "manifests").is_dir())
            self.assertTrue((self.root / "vault" / "AGENTS.md").is_file())
            index = self.root / "vault" / "INDEX.md"
            index.write_text("Owner edit", encoding="utf-8")
            self.assertEqual(self.call("init")[0], 0)
            self.assertEqual(index.read_text(encoding="utf-8"), "Owner edit")

    def test_probe_three_providers_is_read_only_and_omits_text(self):
        cases = [
            ("chatgpt-branched.json", "chatgpt", 0, 1),
            ("claude-blocks.json", "claude", 0, 1),
            ("deepseek-unsupported.json", "deepseek", 3, 0),
            ("deepseek-manual.jsonl", "deepseek", 0, 2),
        ]
        with patch.object(socket, "socket", side_effect=AssertionError("unexpected network access")):
            for filename, provider, expected_code, recognized in cases:
                with self.subTest(filename=filename):
                    code, result = self.call(
                        "import", "probe", FIXTURES / filename, "--provider", provider,
                        "--account", "fixture-1",
                    )
                    self.assertEqual(code, expected_code)
                    self.assertEqual(result["data"]["coverage"]["recognized"], recognized)
                    self.assertNotIn("Fictional mosaic", str(result))
                    self.assertFalse(self.root.exists())

    def test_offline_configuration_resolves_root_relative_to_config(self):
        config = self.root.parent / "config.toml"
        config.write_text('schema_version = 1\ndata_root = "relative-root"\n', encoding="utf-8")
        self.assertEqual(self.call("init", config=config)[0], 0)
        self.assertTrue((config.parent / "relative-root" / "inbox").is_dir())
        config.write_text('schema_version = 1\noffline = false\n', encoding="utf-8")
        code, result = self.call("doctor", config=config)
        self.assertEqual((code, result["error"]), (4, "FORBIDDEN"))

    def test_probe_rejects_malformed_json(self):
        file = self.root.parent / "malformed.json"
        file.write_bytes(b'[{"mapping":]')
        code, result = self.call("import", "probe", file, "--provider", "chatgpt", "--account", "test")
        self.assertEqual((code, result["error"]), (2, "INVALID_INPUT"))
        self.assertEqual(result["data"]["coverage"]["quarantined_members"], 1)

    def test_probe_finds_shards_without_relying_on_filenames(self):
        file = self.root.parent / "package.zip"
        with zipfile.ZipFile(file, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.write(FIXTURES / "chatgpt-branched.json", "export/arbitrary-001.json")
            archive.writestr("index.html", "<p>Synthetic fallback viewer</p>")
        code, result = self.call("import", "probe", file, "--provider", "chatgpt", "--account", "test")
        self.assertEqual(code, 0)
        self.assertEqual(result["data"]["coverage"]["recognized"], 1)
        self.assertEqual(result["data"]["coverage"]["unsupported_members"], 1)
        self.assertFalse(self.root.exists())

    def test_draft_schemas_are_json_with_versioned_contracts(self):
        for name in ("manifest", "normalized"):
            path = FIXTURES.parents[1] / "schemas" / f"{name}-v1.schema.json"
            value = json.loads(path.read_bytes())
            self.assertEqual(value["properties"]["schema_version"]["const"], 1)
