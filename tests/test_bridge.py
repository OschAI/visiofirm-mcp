"""The bridge's refusals quote what an administrator needs to find the failure."""

from __future__ import annotations

import httpx
import pytest

from visiofirm_mcp.bridge import BridgeError, VisioFirm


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
