"""The first two numbers of this package and of VisioFirm: a warning when they differ, once, and no more."""

from __future__ import annotations

import threading

import httpx
import pytest

from visiofirm_mcp import cli
from visiofirm_mcp.bridge import VisioFirm
from visiofirm_mcp.protocol import Session
from visiofirm_mcp.versions import VersionCheck, mismatch

LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def _visiofirm(version: str, health: int = 200) -> VisioFirm:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/health"):
            return httpx.Response(health, json={"version": version})
        return httpx.Response(200, json=[] if request.url.path.endswith("/tools") else {"username": "someone"})

    return VisioFirm("http://vf.test", "vfp_x", transport=httpx.MockTransport(answer))


@pytest.mark.parametrize(
    "mine,server",
    [
        ("2.0.0", "2.0.7"),
        ("2.0.0.dev3+g1234567", "2.1.0"),
        ("2.1.0", "2.0.1.dev4+g1234567"),
        ("2.1.0", "2.0.0b1"),
        ("2.1.0", "0.0.0+unknown"),
    ],
)
def test_nothing_to_say(mine, server):
    assert mismatch(mine, server) is None


def test_it_says_what_to_install():
    newer = mismatch("2.0.3", "2.1.0")
    assert "visiofirm-mcp 2.0.3 is connected to VisioFirm 2.1.0" in newer
    assert 'pip install "visiofirm-mcp==2.1.*" here' in newer and '"visiofirm==2.0.*" where VisioFirm runs' in newer
    # Before 2.0 the two were numbered apart: there is no visiofirm-mcp 1.6 to install.
    older = mismatch("2.0.3", "1.6.1")
    assert "visiofirm-mcp==" not in older and '"visiofirm==2.0.*"' in older


def test_the_clients_of_a_server_share_one_warning(capsys):
    check = VersionCheck("2.0.0")
    for _ in range(2):
        session = Session(_visiofirm("2.1.0"), check_version=check)
        assert session.handle(LIST)["result"] == {"tools": []}
        session.handle(LIST)
    said = capsys.readouterr()
    assert said.err.count("warning") == 1 and said.out == ""  # stdout is the protocol's


def test_no_version_is_no_failure(capsys):
    session = Session(_visiofirm("", health=500), check_version=VersionCheck("2.0.0"))
    assert session.handle(LIST)["result"] == {"tools": []}
    assert capsys.readouterr().err == ""


def test_doctor_says_it_too(monkeypatch, capsys):
    monkeypatch.setattr(cli, "__version__", "2.0.0")
    monkeypatch.setattr(cli, "VisioFirm", lambda url, key: _visiofirm("2.1.0"))
    assert cli.main(["doctor", "--api-key", "vfp_x"]) == 0
    assert "! visiofirm-mcp 2.0.0 is connected to VisioFirm 2.1.0" in capsys.readouterr().out


def test_a_slow_version_holds_nobody_up_and_warns_once(capsys):
    """Two clients ask at the same time: neither waits for the other."""
    both = threading.Barrier(2, timeout=5)
    waited = []

    def answer(request: httpx.Request) -> httpx.Response:
        waited.append(request.extensions["timeout"]["read"])
        both.wait()
        return httpx.Response(200, json={"version": "2.1.0"})

    check = VersionCheck("2.0.0")
    bridge = VisioFirm("http://vf.test", "vfp_x", transport=httpx.MockTransport(answer))
    threads = [threading.Thread(target=check, args=(bridge,)) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(waited) == 2 and max(waited) <= 10
    assert capsys.readouterr().err.count("warning") == 1
