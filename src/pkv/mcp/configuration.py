import sys
from pathlib import Path

SERVER_NAME = "personal-knowledge-vault"


def server_parameters(config, audience="cloud", organize=False, clean=False):
    return {
        "command": sys.executable,
        "args": ["-B", "-m", "pkv", "--root", str(config.root), "mcp", "serve", "--audience", audience, *(["--organize"] if organize else []), *(["--clean"] if clean else [])],
        "env": {"PYTHONPATH": str(Path(__file__).resolve().parents[2])},
    }


def client_configuration(config, audience="cloud", organize=False, clean=False):
    return {"mcpServers": {"clean" if clean else SERVER_NAME: server_parameters(config, audience, organize, clean)}}
