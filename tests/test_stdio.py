"""Test the stdio boundary even when the core uses an older interpreter."""

import json
import os
import subprocess
import sys
from pathlib import Path
from threading import Timer

import pytest


def test_stdio() -> None:
    interpreter = os.environ.get("MCP_PYTHON")
    if not interpreter:
        pytest.importorskip("mcp")
        interpreter = sys.executable
    bootstrap = """
from test_client import Fake
from nso_mn import mcp_server
mcp_server._clients = {"mn": Fake("search_index").client}
mcp_server.main()
"""
    messages = [
        dict(id=1, method="initialize", params=dict(
            protocolVersion="2025-11-25", capabilities={},
            clientInfo=dict(name="offline-test", version="1"))),
        dict(method="notifications/initialized"),
        dict(id=2, method="tools/call", params=dict(
            name="search_tables", arguments=dict(query="индекс", limit=1))),
    ]
    with subprocess.Popen([interpreter, "-c", bootstrap], cwd=Path(__file__).parent,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          encoding="utf-8") as process:
        timer = Timer(20, process.kill)
        timer.start()
        try:
            assert process.stdin and process.stdout
            for message in messages:
                process.stdin.write(json.dumps(dict(jsonrpc="2.0", **message)) + "\n")
                process.stdin.flush()
                if "id" in message:
                    reply = json.loads(process.stdout.readline())
                    assert reply["id"] == message["id"] and "result" in reply
            assert "DT_NSO_2700_005V1.px" in str(reply["result"])
            process.stdin.close()
            assert process.wait(timeout=5) == 0
        finally:
            timer.cancel()
            if process.poll() is None:
                process.kill()
