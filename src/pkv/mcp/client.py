import asyncio

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from ..errors import EXIT_CODES, PKVError
from .configuration import server_parameters


async def _search(config, arguments):
    settings = StdioServerParameters(**server_parameters(config, "local"))
    async with Client(settings, read_timeout_seconds=15) as client:
        result = await client.call_tool("search_knowledge", arguments)
    response = result.structured_content
    if result.is_error or not isinstance(response, dict):
        raise PKVError("BACKEND_UNAVAILABLE", "The local MCP client did not receive a search result.")
    if response.get("status") != "ok":
        code = response.get("code")
        error = code if isinstance(code, str) and code in EXIT_CODES else "INTERNAL"
        raise PKVError(error, "The local MCP server rejected the search.")
    return response


def search_vault(config, *, query, kind, limit, cursor):
    if not query.strip() or len(query) > 300 or not 1 <= limit <= 10 or (cursor and len(cursor) > 256):
        raise PKVError("INVALID_INPUT", "Use a query of 1–300 characters and a result limit of 1–10.")
    arguments = {"query": query, "type": kind, "limit": limit, "cursor": cursor}
    try:
        return asyncio.run(_search(config, arguments))
    except PKVError:
        raise
    except (OSError, RuntimeError, ExceptionGroup) as exc:
        raise PKVError("BACKEND_UNAVAILABLE", "The local MCP subprocess could not complete the search.") from exc
