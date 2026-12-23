"""Call one of the vault's MCP tools from a terminal, for an AI whose app is not connected to the vault.

    python scripts/vault_tool.py read_book book=b007 page=12
    python scripts/vault_tool.py save_book_page book=b007 title="Brakes" body=@page.md

A value that starts with @ is read from that file. PowerShell drops the quotes in a list, so put lists in a .json file. Without a tool name, the tools are listed.
"""
import asyncio
import base64
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from pkv.config import load_config
from pkv.mcp.configuration import server_parameters


def value(text):
    if text.startswith("@"):
        words = Path(text[1:]).read_text(encoding="utf-8-sig")
        return json.loads(words) if text.lower().endswith(".json") else words
    try:
        return json.loads(text)
    except ValueError:
        return text


async def main(arguments):
    config = load_config(None, REPO.parent / "private-data")
    settings = StdioServerParameters(**server_parameters(config, "cloud", True))
    async with Client(settings, read_timeout_seconds=120) as client:
        if not arguments:
            for tool in (await client.list_tools()).tools:
                print(f"{tool.name}({', '.join(tool.input_schema.get('properties', {}))}): {(tool.description or '').splitlines()[0]}")
            return
        result = await client.call_tool(arguments[0], dict((name, value(text)) for name, text in (item.split("=", 1) for item in arguments[1:])))
    data = result.structured_content
    if data is None:
        for part in result.content:
            if part.type == "image":
                path = REPO / ".work" / f"{'-'.join([arguments[0], *arguments[1:]]).translate({ord(mark): '-' for mark in '=,[] @/'})}.png"
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(base64.b64decode(part.data))
                print("Picture saved to", path)
            else:
                print(part.text)
        return
    text = data.pop("text", None) or data.pop("guide", None)
    print(json.dumps(data, ensure_ascii=False, indent=1))
    if text:
        print(text)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main(sys.argv[1:]))
