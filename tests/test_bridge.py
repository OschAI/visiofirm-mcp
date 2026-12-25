"""The bridge's refusals quote what an administrator needs to find the failure."""

from __future__ import annotations

import httpx
import pytest

from visiofirm_mcp import bridge
from visiofirm_mcp.bridge import BridgeError, VisioFirm, connection


def _answering(status: int, body: dict, headers: dict | None = None) -> VisioFirm:
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body, headers=headers))
    return VisioFirm("http://vf.test", "vfp_x", transport=transport)


def test_a_server_error_names_its_incident_and_request():
    vf = _answering(
        500, {"error": "internal_error", "detail": "Unexpected", "incident": "66f82c2f4b35", "request_id": "2b05e447"}
    )
    with pytest.raises(BridgeError) as failed:
        vf.version()
    assert str(failed.value) == "VisioFirm refused (500): Unexpected (incident 66f82c2f4b35, request 2b05e447)"
    assert failed.value.status == 500


def test_a_refusal_names_its_request():
    vf = _answering(404, {"error": "not_found", "detail": "Project not found"}, {"X-Request-ID": "abcd1234"})
    with pytest.raises(BridgeError, match=r"refused \(404\): Project not found \(request abcd1234\)$"):
        vf.version()


def test_another_server_at_the_address_is_said():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<html>"))
    with pytest.raises(BridgeError, match="is the address right"):
        VisioFirm("http://vf.test", "vfp_x", transport=transport).tools()


@pytest.mark.parametrize("broken", [httpx.RemoteProtocolError, httpx.ReadError, httpx.ReadTimeout])
def test_an_answer_cut_off_says_that_the_call_may_have_run(broken):
    def visiofirm(request: httpx.Request) -> httpx.Response:
        raise broken("peer closed connection")

    vf = VisioFirm("http://vf.test", "vfp_x", transport=httpx.MockTransport(visiofirm))
    with pytest.raises(BridgeError, match=r"was cut off.*may have done"):
        vf.call("commit", {})


def test_closing_one_caller_leaves_a_shared_connection_open():
    class Counted(httpx.MockTransport):
        closed = 0

        def close(self) -> None:
            self.closed += 1

    shared = Counted(lambda request: httpx.Response(200, json={"version": "2.0.0"}))
    first, second = (VisioFirm("http://vf.test", "vfp_x", transport=shared) for _ in range(2))
    first.close()
    assert shared.closed == 0 and second.version() == "2.0.0"


def test_a_connection_of_its_own_is_closed(monkeypatch):
    made = connection()
    closed = []
    monkeypatch.setattr(made, "close", lambda: closed.append(True))
    monkeypatch.setattr(bridge, "connection", lambda: made)
    VisioFirm("http://vf.test", "vfp_x").close()
    assert closed
