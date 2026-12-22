"""Whatever one message holds, the next one is answered."""

from __future__ import annotations

import json
import os
import subprocess
import sys

import httpx
import pytest
from fake_visiofirm import fake_visiofirm
from test_http import INIT, serving

PING = {"jsonrpc": "2.0", "id": 99, "method": "ping"}
SECRET = "vfp_secret"
DEEP = b"[" * 100_000 + b"]" * 100_000


def _call(name: object, **arguments: object) -> bytes:
    params = {"name": name, "arguments": arguments}
    return json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": params}).encode()


# Message, and the code it is answered with.
BAD = {
    "a newline in the name": (_call("a\nb"), -32602),
    "a zero in the name": (_call("a\x00"), -32602),
    "a path in the name": (_call("../../me"), -32602),
    "dots for a name": (_call(".."), -32602),
    "a long name": (_call("x" * 70_000), -32603),
    "half a character": (_call("ok", text="\ud800"), -32603),
    "deep JSON": (DEEP, -32700),
    "a method that is no name": (b'{"jsonrpc":"2.0","id":7,"method":[]}', -32600),
    "an id that is no id": (b'{"jsonrpc":"2.0","id":[7],"method":"ping"}', -32600),
}


@pytest.mark.parametrize("message,code", BAD.values(), ids=BAD)
def test_over_stdio(message, code):
    with fake_visiofirm() as (url, _):
        done = subprocess.run(
            [sys.executable, "-m", "visiofirm_mcp"],
            input=message + b"\n" + json.dumps(PING).encode() + b"\n",
            env={**os.environ, "VISIOFIRM_URL": url, "VISIOFIRM_API_KEY": SECRET},
            capture_output=True,
            timeout=60,
        )
    answers = [json.loads(line) for line in done.stdout.splitlines()]
    assert [answer.get("error", {}).get("code") for answer in answers] == [code, None], done.stderr[-500:]
    assert SECRET.encode() not in done.stdout + done.stderr


@pytest.mark.parametrize("message,code", BAD.values(), ids=BAD)
def test_over_http(message, code, capsys):
    with fake_visiofirm() as (url, _), serving(url) as (address, _):
        headers = {"Authorization": f"Bearer {SECRET}"}
        started = httpx.post(f"{address}/mcp", json=INIT, headers=headers)
        headers["Mcp-Session-Id"] = started.headers["mcp-session-id"]
        answer = httpx.post(f"{address}/mcp", content=message, headers=headers)
        assert answer.json()["error"]["code"] == code
        assert httpx.post(f"{address}/mcp", json=PING, headers=headers).json()["result"] == {}
    assert SECRET not in capsys.readouterr().err


def test_a_tool_without_a_name_and_a_session_without_an_id():
    with fake_visiofirm(agent__tools=[{}], agent__sessions={}) as (url, _), serving(url) as (address, _):
        headers = {"Authorization": f"Bearer {SECRET}"}
        started = httpx.post(f"{address}/mcp", json=INIT, headers=headers)
        headers["Mcp-Session-Id"] = started.headers["mcp-session-id"]
        listed = httpx.post(f"{address}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=headers)
        assert listed.json()["error"]["code"] == -32603
        # The session is optional: the call is made without one.
        called = httpx.post(f"{address}/mcp", content=_call("ok"), headers=headers).json()
        assert called["result"]["content"][0]["text"] == "done"
