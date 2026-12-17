"""The bridge's refusals quote what an administrator needs to find the failure."""

from __future__ import annotations

import httpx
import pytest

from visiofirm_mcp.bridge import BridgeError, VisioFirm


def _answering(status: int, body: dict, headers: dict | None = None) -> VisioFirm:
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body, headers=headers))
    vf = VisioFirm("http://vf.test", "vfp_x")
    vf._client = httpx.Client(base_url="http://vf.test/api/v1", transport=transport)
    return vf


def test_a_server_error_names_its_incident_and_request():
    vf = _answering(
        500, {"error": "internal_error", "detail": "Unexpected", "incident": "66f82c2f4b35", "request_id": "2b05e447"}
    )
    with pytest.raises(BridgeError) as failed:
        vf.health()
    assert str(failed.value) == "VisioFirm refused (500): Unexpected (incident 66f82c2f4b35, request 2b05e447)"
    assert failed.value.status == 500


def test_a_refusal_names_its_request():
    vf = _answering(404, {"error": "not_found", "detail": "Project not found"}, {"X-Request-ID": "abcd1234"})
    with pytest.raises(BridgeError, match=r"refused \(404\): Project not found \(request abcd1234\)$"):
        vf.health()
