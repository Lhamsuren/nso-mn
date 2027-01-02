"""Exercise the hosted CLI on loopback with offline upstream clients."""

import json
import socket
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

import pytest

pytest.importorskip("mcp")
from nso_mn import __version__


def test_http():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    bootstrap = """
from test_client import Fake
from nso_mn import mcp_server as api
api.Client = lambda *args, **kwargs: Fake("search_index").client
api.main()
"""

    def request(path="/mcp", body=None, **headers):
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET" if body is None else "POST", path, body, {
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream", **headers})
            reply = conn.getresponse()
            assert "Mcp-Session-Id" not in reply.headers
            data = reply.read()
            if reply.status == 200:
                assert reply.headers.get_content_type() == "application/json"
                return 200, json.loads(data)
            return reply.status, data
        finally:
            conn.close()

    def rpc(method, **params):
        body = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params))
        status, reply = request(body=body)
        assert status == 200, reply
        return reply["result"]

    with subprocess.Popen([sys.executable, "-c", bootstrap, "--http", "--port", str(port),
                           "--allowed-host", "mongoldata.cloud"], cwd=Path(__file__).parent,
                          stderr=subprocess.PIPE) as process:
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    health = request("/healthz")
                    break
                except ConnectionRefusedError:
                    if process.poll() is not None:
                        pytest.fail(process.stderr.read().decode(errors="replace"))
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.05)
            assert health == (200, {"status": "ok", "version": __version__})
            init = rpc("initialize", protocolVersion="2025-11-25", capabilities={},
                       clientInfo={"name": "offline", "version": "1"})
            assert init["serverInfo"]["name"] == "nso-mn"
            assert init["protocolVersion"] == "2025-11-25"
            tools = rpc("tools/list")["tools"]
            assert len(tools) == 3 and all(t["annotations"]["readOnlyHint"] for t in tools)
            assert all(t["inputSchema"]["additionalProperties"] is False for t in tools)
            typo = rpc("tools/call", name="search_tables",
                       arguments={"query": "x", "querys": "x"})
            assert typo["isError"] and "querys" in str(typo)
            for _ in range(2):
                result = rpc("tools/call", name="search_tables", arguments={"query": "private-term"})
                assert "DT_NSO_2700_005V1.px" in str(result)
            assert request(body=b"{}", Host="evil.test")[0] == 421
            assert request(body=b"{}", Origin="https://evil.test")[0] == 403
            assert request(body=b"x" * 70000)[0] == 413
            assert request()[0] == 405
            for origin in ("https://claude.ai", "https://chatgpt.com"):
                assert request(Host="mongoldata.cloud", Origin=origin)[0] == 405
        finally:
            process.kill()
            logs = process.communicate(timeout=5)[1]
        assert b"private-term" not in logs
        assert b"tool=search_tables lang=mn cache=miss" in logs
        assert b"tool=search_tables lang=mn cache=hit" in logs
