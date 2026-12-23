import asyncio
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from pkv.cli import main

PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests" / "fixtures"


@unittest.skipUnless(importlib.util.find_spec("mcp") and importlib.util.find_spec("yaml"),
                     "MCP tests require the pinned local MCP and PyYAML dependencies")
class MCPTests(unittest.TestCase):
    def setUp(self):
        temporary = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = temporary / "private"
        self.guard = temporary / "network_guard"
        self.guard.mkdir()
        (self.guard / "sitecustomize.py").write_text(
            """import ipaddress
import sys
def guard(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        address = args[1] if event == 'socket.connect' else args[0]
        host = address[0] if isinstance(address, tuple) else address
        if host in (None, '', 'localhost'):
            return
        try:
            if ipaddress.ip_address(host).is_loopback:
                return
        except (TypeError, ValueError):
            pass
        raise RuntimeError('Unexpected outbound network access in MCP subprocess')
sys.addaudithook(guard)
""", encoding="utf-8",
        )
        self.assertEqual(self.call("init")[0], 0)

    def call(self, *args):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--root", str(self.root), "--json", *map(str, args)])
        return code, json.loads(output.getvalue())

    def test_stdio_read_only_tools_respect_live_privacy(self):
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters

        export = self.root / "inbox" / "synthetic-claude.json"
        shutil.copyfile(FIXTURES / "claude-blocks.json", export)
        code, added = self.call("import", "add", export, "--provider", "claude", "--account", "fixture")
        self.assertEqual(code, 0, added)
        [source] = added["data"]["sources"]
        self.assertEqual(self.call("reindex", "--source-provider", "claude", "--source-account", "fixture")[0], 0)

        draft = self.root / "vault" / "11-Inbox" / "sample.md"
        draft.write_text("Unique synthetic permission phrase for the owner.", encoding="utf-8")
        code, manual = self.call("note", "add", "--file", draft, "--type", "idea", "--title", "Temporary sample")
        self.assertEqual(code, 0, manual)
        self.assertEqual(self.call("reindex", "--source-provider", "claude", "--source-account", "fixture")[0], 0)
        manual_file = self.root / "vault" / manual["data"]["path"]

        code, config = self.call("mcp", "config", "--audience", "local")
        self.assertEqual(code, 0, config)
        params = config["mcpServers"]["personal-knowledge-vault"]
        self.assertEqual(Path(params["command"]), Path(sys.executable))
        params["env"]["PYTHONPATH"] = os.pathsep.join((str(self.guard), params["env"]["PYTHONPATH"]))
        launch = StdioServerParameters(**params)

        async def check():
            async with Client(launch, read_timeout_seconds=20) as client:
                tools = await client.list_tools()
                self.assertEqual({tool.name for tool in tools.tools},
                                 {"get_document", "get_index", "get_status", "search_knowledge"})
                self.assertTrue(all(tool.annotations.read_only_hint and not tool.annotations.open_world_hint
                                    for tool in tools.tools))
                status = (await client.call_tool("get_status")).structured_content
                self.assertEqual((status["scope"], status["transport"]), ("approved_vault", "stdio"))
                index = (await client.call_tool("get_index")).structured_content
                self.assertEqual(index["path"], "INDEX.md")
                self.assertIn("Sources", index["body"])
                result = (await client.call_tool("search_knowledge", {"query": "Fictional mosaic"})).structured_content
                self.assertEqual(result["results"][0]["id"], source["source_id"])
                result = (await client.call_tool("search_knowledge", {"query": "three blue tiles"})).structured_content
                self.assertEqual(result["results"], [])
                doc = (await client.call_tool("get_document", {"id": source["source_id"], "max_tokens": 25})).structured_content
                self.assertEqual(doc["document"]["id"], source["source_id"])
                self.assertLessEqual(len(doc["document"]["body"].encode("utf-8")), 25)
                self.assertIsNotNone(doc["next_cursor"])
                self.assertNotIn("three blue tiles", str(doc))
                manual_file.write_bytes(manual_file.read_bytes().replace(
                    b'sensitivity: "private"', b'sensitivity: "restricted"'
                ))
                result = (await client.call_tool("search_knowledge", {"query": "Unique synthetic permission"})).structured_content
                self.assertEqual(result["results"], [])
                omitted = (await client.call_tool("get_document", {"id": manual["data"]["id"]})).structured_content
                self.assertEqual(omitted, {"status": "error", "code": "NOT_FOUND"})

        asyncio.run(check())

    def test_cli_search_uses_real_mcp_subprocess(self):
        export = self.root / "inbox" / "synthetic-claude.json"
        shutil.copyfile(FIXTURES / "claude-blocks.json", export)
        added = self.call("import", "add", export, "--provider", "claude", "--account", "fixture")[1]
        self.assertEqual(self.call("reindex")[0], 0)
        code, response = self.call("mcp", "search", "Fictional mosaic", "--type", "source", "--limit", "1")
        self.assertEqual(code, 0, response)
        self.assertEqual(response["data"]["transport"], "stdio")
        [hit] = response["data"]["results"]
        self.assertEqual(hit["id"], added["data"]["sources"][0]["source_id"])
        self.assertIsNotNone(response["index_revision"])
        self.assertEqual(self.call("mcp", "search", "mosaic", "--limit", "11")[0], 2)

        # A client registered without an audience is treated as cloud and sees no private card.
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters

        params = self.call("mcp", "config")[1]["mcpServers"]["personal-knowledge-vault"]

        async def check():
            async with Client(StdioServerParameters(**params), read_timeout_seconds=20) as client:
                found = (await client.call_tool("search_knowledge", {"query": "Fictional mosaic"})).structured_content
                self.assertEqual((found["status"], found["results"]), ("ok", []))
                denied = (await client.call_tool("get_document", {"id": hit["id"]})).structured_content
                self.assertEqual(denied, {"status": "error", "code": "NOT_FOUND"})

        asyncio.run(check())
