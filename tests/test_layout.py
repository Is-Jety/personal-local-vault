import json
import re
import os
import unittest
from unittest.mock import patch

from pkv import organize
from pkv.ingest import storage
from pkv.config import load_config
from pkv.errors import PKVError
from pkv.vault.graph import color_graph
from pkv.vault.renumber import FOLDERS, renumber
from pkv.vault.service import Vault

import test_organize


class RenumberTests(test_organize.OrganizeTests):
    """Turns a current vault into an old one, then moves it forward."""

    def make_old(self):
        vault = self.root / "vault"
        back = {new: old for old, new in FOLDERS.items()}
        state = self.root / "operations/vault-generated.json"
        for path in [*vault.rglob("*.md"), *vault.rglob("*.json"), state]:
            if ".obsidian" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            for new, old in back.items():
                text = text.replace(new, old)
            path.write_text(text, encoding="utf-8", newline="\n")
        for new, old in back.items():
            (vault / new).rename(vault / old)
        (vault / "11-Archive").mkdir()
        hashes = json.loads(state.read_text(encoding="utf-8"))
        for path in hashes:
            data = (vault / path).read_bytes()
            if path.startswith("09-Sources/"):
                data = data.split(b"\n## Owner notes\n", 1)[0]
            hashes[path] = self.vault._managed_hash(data, "")
        state.write_text(json.dumps(hashes), encoding="utf-8")

    def test_an_old_vault_moves_with_its_links(self):
        notes = self.summaries()
        shed = self.save(title="Shed", body="A shed.", sources=[notes["pump"], notes["roof"]])
        roof = self.save(title="Roof", body=f"On [the shed]({shed['id']}).", sources=[notes["roof"]], parent_id=shed["id"])
        page = self.root / "vault/00-Topics/Shed/Shed.md"
        page.write_text(page.read_text(encoding="utf-8") + "Mine: [index](../../INDEX.md), [[00-Topics/Shed/Roof/Roof]]\n",
                        encoding="utf-8", newline="\n")
        self.make_old()
        self.assertTrue((self.root / "vault/Topics/Shed/Shed.md").is_file())
        with self.assertRaises(PKVError):
            organize.topics(Vault(self.config), True)
        result = renumber(self.config)
        self.assertTrue(result["changed"])
        self.assertTrue((self.root / "backups" / result["backup"] / "Topics/Shed/Shed.md").is_file())
        self.assertEqual(sorted(path.name for path in (self.root / "vault").iterdir() if path.is_dir() and path.name[0] != "."),
                         sorted([*FOLDERS.values(), "12-Books", "13-Archive"]))
        vault = Vault(self.config)
        self.assertTrue(vault.validate()["valid"])
        self.assertIn(f"[the shed]({shed['id']})", organize.read_topic(vault, True, roof["id"])["body"])
        text = page.read_text(encoding="utf-8")
        self.assertIn("../../01-Summaries/", text)
        self.assertIn("[[00-Topics/Shed/Roof/Roof]]", text)
        self.assertEqual(renumber(self.config), {"changed": False})

    def test_a_briefly_locked_file_is_retried(self):
        real, calls = os.replace, []

        def locked(source, target):
            calls.append(target)
            if len(calls) < 3:
                raise PermissionError
            return real(source, target)

        with patch.object(storage.os, "replace", side_effect=locked), patch.object(storage.os, "name", "nt"):
            storage.atomic_bytes(self.root / "operations/sample.txt", b"kite")
        self.assertEqual(((self.root / "operations/sample.txt").read_bytes(), len(calls)), (b"kite", 3))

    def test_graph_colors_keep_the_owners_settings(self):
        path = self.root / "vault/.obsidian/graph.json"
        mine = {"query": "tag:#kite", "color": {"a": 1, "rgb": 1}}
        path.write_text(json.dumps({"scale": 2, "colorGroups": [mine], "search": "kite -path:08-Indexes -path:09-Sources -file:INDEX -file:AGENTS"}), encoding="utf-8")
        self.assertEqual(color_graph(self.vault)["your_groups_kept"], 1)
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["scale"], saved["colorGroups"][0]), (2, mine))
        self.assertTrue(saved["search"].startswith("kite -path:"))
        self.assertNotIn("08-Indexes", saved["search"])
        # A note about "AI agents" must stay visible. Only the two files at the top of the vault are hidden.
        self.assertNotIn("file:", saved["search"])
        hidden = re.compile(re.search(r"-path:/(.+?)/(?: |$)", saved["search"])[1], re.I)
        self.assertEqual([name for name in ("AGENTS.md", "INDEX.md", "00-Topics/Prompting AI Agents.md") if hidden.search(name)], ["AGENTS.md", "INDEX.md"])
        self.assertFalse(color_graph(self.vault)["changed"])


for name in list(vars(test_organize.OrganizeTests)):
    if name.startswith("test_"):
        setattr(RenumberTests, name, None)  # Only the helpers are shared.


if __name__ == "__main__":
    unittest.main()
