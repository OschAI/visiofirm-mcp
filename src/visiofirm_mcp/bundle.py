"""Build a Claude Desktop extension (``.mcpb``) for one-click install.

The bundle is self-contained: this package and its pure-Python dependencies
are vendored under ``server/lib``, so installing it needs nothing but the
Python Claude Desktop finds. Claude Desktop asks for the VisioFirm URL and API
key at install time (``user_config``) and keeps the key in the OS keychain.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from importlib.metadata import requires
from pathlib import Path

from visiofirm_mcp import __version__
from visiofirm_mcp.json_object import JsonObject

OLDEST_PYTHON = "3.11"

# Runs on whatever ``python3`` is, which macOS has at 3.9: it says so before importing anything.
MAIN = """import os, sys
if sys.version_info < (3, 11):
    sys.exit("VisioFirm needs Python 3.11 or later; python3 here is " + sys.version.split()[0])
here = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(here, "lib"))
from visiofirm_mcp.cli import main
sys.exit(main(["serve"]))
"""


def _manifest(default_url: str) -> JsonObject:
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
        "compatibility": {"platforms": ["darwin", "win32", "linux"], "runtimes": {"python": f">={OLDEST_PYTHON}"}},
    }


def _vendor(lib: Path) -> None:
    """The dependencies, for the oldest Python supported: a newer one may need fewer."""
    uv = shutil.which("uv")
    if importlib.util.find_spec("pip"):
        installer = [sys.executable, "-m", "pip", "install", "--no-compile"]
    elif uv:  # its environments have no pip
        installer = [uv, "pip", "install"]
    else:
        raise RuntimeError("Building the bundle needs pip or uv")
    needed = [name for name in requires("visiofirm-mcp") or [] if "extra ==" not in name]
    options = ["--quiet", "--target", str(lib), "--python-version", OLDEST_PYTHON, "--only-binary", ":all:"]
    subprocess.run([*installer, *options, *needed], check=True)


def build(out: Path, *, default_url: str) -> Path:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lib = root / "server" / "lib"
        lib.mkdir(parents=True)
        _vendor(lib)
        shutil.copytree(Path(__file__).resolve().parent, lib / "visiofirm_mcp")
        (root / "server" / "main.py").write_text(MAIN, encoding="utf-8")
        (root / "manifest.json").write_text(json.dumps(_manifest(default_url), indent=2), encoding="utf-8")
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(root.rglob("*")):
                if path.is_file() and "__pycache__" not in path.parts:
                    archive.write(path, path.relative_to(root).as_posix())
    return out
