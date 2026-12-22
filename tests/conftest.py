"""A real VisioFirm server for the tests, in a throwaway cache directory.

The server runs in its own process with the Python that has VisioFirm
installed (``VISIOFIRM_PYTHON``, default: this interpreter), so these tests
exercise exactly what an MCP client would reach.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
import pytest

PYTHON = os.environ.get("VISIOFIRM_PYTHON", sys.executable)


def _account(env: dict[str, str], username: str) -> str:
    """A new account's API key. The first account administers the install."""
    command = [PYTHON, "-m", "visiofirm", "users", "add", "--username", username, "--email", f"{username}@mcp.test"]
    made = subprocess.run(
        [*command, "--password", "pw-for-tests", "--api-key"], env=env, capture_output=True, text=True, check=True
    )
    return re.search(r"API key: (\S+)", made.stdout + made.stderr)[1]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _png(seed: int) -> bytes:
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(seed)
    buffer = io.BytesIO()
    Image.fromarray(rng.integers(0, 255, (160, 240, 3), dtype=np.uint8)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture(scope="session")
def visiofirm():
    cache = Path(tempfile.mkdtemp(prefix="vf-mcp-tests-"))
    env = {**os.environ, "VISIOFIRM_CACHE_DIR": str(cache)}
    key, other_key = _account(env, "mcpuser"), _account(env, "other")
    port = _free_port()
    # The server's log goes to a file: an undrained pipe fills (download
    # progress bars, warnings) and then blocks the server mid-request.
    log = (cache / "server.log").open("wb")
    server = subprocess.Popen(
        [
            PYTHON,
            "-m",
            "visiofirm",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--no-browser",
            "--log-level",
            "warning",
        ],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=log,
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            if httpx.get(f"{url}/api/v1/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if server.poll() is not None:
            raise RuntimeError((cache / "server.log").read_text(errors="replace"))
        time.sleep(0.5)
    else:
        server.kill()
        raise RuntimeError("VisioFirm did not start")

    api = httpx.Client(base_url=f"{url}/api/v1", headers={"Authorization": f"Bearer {key}"}, timeout=60)
    made = api.post("/projects", json={"name": "McpPlay", "setup_type": "Bounding Box", "classes": ["car", "person"]})
    assert made.status_code == 201, made.text
    files = [("files", (f"m{i}.png", _png(i), "image/png")) for i in range(3)]
    assert api.post("/projects/McpPlay/images", files=files).json()["added"] == 3
    # A project of several tasks, for the task tools.
    made = api.post(
        "/projects",
        json={
            "name": "McpTasks",
            "setup_type": "Multi-task",
            "tasks": [{"key": "objects", "type": "box", "name": "Objects", "classes": ["car"]}],
        },
    )
    assert made.status_code == 201, made.text
    assert (
        api.post("/projects/McpTasks/images", files=[("files", ("t0.png", _png(7), "image/png"))]).json()["added"] == 1
    )
    yield {
        "url": url,
        "key": key,
        "other_key": other_key,
        "api": api,
        "project": "McpPlay",
        "python": PYTHON,
        "env": env,
    }
    api.close()
    server.terminate()
    try:
        server.wait(timeout=15)
    except subprocess.TimeoutExpired:
        server.kill()
    log.close()
    shutil.rmtree(cache, ignore_errors=True)
