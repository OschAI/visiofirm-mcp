"""The rules of the code that ruff and mypy cannot check: no Any, no attribute named at run time, no
exemption inside a file, and files of 500 lines at most."""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCES = [path for path in (ROOT / "src").rglob("*.py") if path.name != "_version.py"]
BANNED = {"Any", "getattr", "setattr", "hasattr", "delattr", "vars", "attrgetter", "methodcaller", "__dict__"}
EXEMPTION = re.compile(r"#\s*(?:type:\s*ignore|noqa|(?:mypy|ruff|fmt|isort|pragma):)", re.IGNORECASE)


@pytest.mark.parametrize("path", SOURCES, ids=lambda path: path.name)
def test_no_any_no_dynamic_attribute_no_exemption(path):
    source = path.read_text(encoding="utf-8")
    words = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            words.add(node.id)
        elif isinstance(node, ast.Attribute):
            words.add(node.attr)
        elif isinstance(node, ast.alias):
            words.add(node.name)
    assert not words & BANNED
    comments = [t.string for t in tokenize.generate_tokens(io.StringIO(source).readline) if t.type == tokenize.COMMENT]
    assert not [comment for comment in comments if EXEMPTION.search(comment)]


@pytest.mark.parametrize("path", [*SOURCES, *(ROOT / "tests").glob("*.py")], ids=lambda path: path.name)
def test_files_stay_short(path):
    assert len(path.read_text(encoding="utf-8").splitlines()) <= 500
