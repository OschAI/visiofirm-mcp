"""Build a Claude Desktop extension (``.mcpb``) for one-click install.

The bundle is self-contained: this package and its pure-Python dependencies
are vendored under ``server/lib``, so installing it needs nothing but the
Python Claude Desktop finds. Claude Desktop asks for the VisioFirm URL and API
key at install time (``user_config``) and keeps the key in the OS keychain.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from visiofirm_mcp import __version__

MAIN = """import os, sys
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "lib"))
from visiofirm_mcp.cli import main
sys.exit(main(["serve"]))
"""


def manifest(default_url: str = "http://localhost:8000") -> dict:
    return {
        "manifest_version": "0.3",
        "name": "visiofirm",
        "display_name": "VisioFirm",
        "version": __version__,
        "description": "Label computer-vision datasets in VisioFirm: detect, segment, review and version annotations.",
        "long_description": "Connects Claude to a VisioFirm server. Claude can look at images with their "
        "annotations, run the detector with any prompt, write predictions for review, flag images, and commit "
        "dataset versions. Destructive actions return a dry run unless confirmed.",
        "author": {"name": "VisioFirm"},
        "homepage": "https://github.com/OschAI/VisioFirm",
        "license": "Apache-2.0",
        "keywords": ["computer vision", "annotation", "labeling", "dataset"],
        "server": {
            "type": "python",
            "entry_point": "server/main.py",
            "mcp_config": {
                "command": "python3" if sys.platform != "win32" else "python",
                "args": ["${__dirname}/server/main.py"],
                "env": {
                    "VISIOFIRM_URL": "${user_config.visiofirm_url}",
                    "VISIOFIRM_API_KEY": "${user_config.api_key}",
                    "VISIOFIRM_PROJECT": "${user_config.project}",
                },
            },
        },
        "user_config": {
            "visiofirm_url": {
                "type": "string",
                "title": "VisioFirm URL",
                "description": "Where VisioFirm runs.",
                "default": default_url,
                "required": True,
            },
            "api_key": {
                "type": "string",
                "title": "API key",
                "description": "An access token from Settings > Security in VisioFirm.",
                "sensitive": True,
                "required": True,
            },
            "project": {"type": "string", "title": "Default project (optional)", "default": "", "required": False},
        },
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"python": ">=3.11"}},
    }


def build(out: Path, *, default_url: str = "http://localhost:8000") -> Path:
    source = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lib = root / "server" / "lib"
        lib.mkdir(parents=True)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--no-compile", "--target", str(lib), "httpx>=0.27"],
            check=True,
        )
        shutil.copytree(source, lib / "visiofirm_mcp", ignore=shutil.ignore_patterns("__pycache__"))
        (root / "server" / "main.py").write_text(MAIN)
        (root / "manifest.json").write_text(json.dumps(manifest(default_url), indent=2))
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts:
                    archive.write(path, path.relative_to(root).as_posix())
    return out
