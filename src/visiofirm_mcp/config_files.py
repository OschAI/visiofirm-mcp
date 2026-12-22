"""A client's configuration file, in JSON or YAML: our entry added, removed or shown.

Whatever else the file holds is kept, and the file is copied before it changes.
"""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from visiofirm_mcp.json_object import JsonObject, json_object
from visiofirm_mcp.launch import Launch

NAME = "visiofirm"


@dataclass(frozen=True)
class Format:
    load: Callable[[str], object]
    dump: Callable[[JsonObject], str]


@dataclass(frozen=True)
class ConfigFile:
    """Our entry in one section of a client's configuration file."""

    path_of: Callable[[], Path]
    section: str
    entry_of: Callable[[Launch], JsonObject]
    format: Format

    def install(self, launch: Launch) -> str:
        path = self.path_of()
        data, entries = self._read(path)
        return self._write(path, {**data, self.section: {**entries, NAME: self.entry_of(launch)}})

    def uninstall(self) -> str:
        path = self.path_of()
        data, entries = self._read(path)
        if NAME not in entries:
            return f"not in {path}"
        kept = {name: entry for name, entry in entries.items() if name != NAME}
        return self._write(path, {**data, self.section: kept})

    def snippet(self, launch: Launch) -> str:
        return f"# {self.path_of()}\n" + self.format.dump({self.section: {NAME: self.entry_of(launch)}})

    def _read(self, path: Path) -> tuple[JsonObject, JsonObject]:
        """The whole file and our section of it, each empty when missing."""
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        data = json_object(self.format.load(text) or {}, str(path)) if text.strip() else {}
        return data, json_object(data.get(self.section) or {}, f"{self.section} in {path}")

    def _write(self, path: Path, data: JsonObject) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        saved = ""
        if path.exists():
            backup = path.with_name(f"{path.name}.bak-{time.strftime('%Y%m%d%H%M%S')}")
            shutil.copy2(path, backup)
            saved = f" (backup: {backup.name})"
        path.write_text(self.format.dump(data).rstrip("\n") + "\n", encoding="utf-8")
        return f"wrote {path}{saved}"


def _load_json(text: str) -> object:
    found: object = json.loads(_strip_jsonc(text))
    return found


def _strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments and trailing commas, outside strings."""
    out, i, in_string = [], 0, False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 1
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
            out.append(ch)
        elif text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        else:
            out.append(ch)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _load_yaml(text: str) -> object:
    if not importlib.util.find_spec("yaml"):
        raise RuntimeError('this agent\'s file is YAML: pip install "visiofirm-mcp[yaml]" first')
    import yaml

    try:
        found: object = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"not valid YAML: {exc}") from exc
    return found


def _dump_yaml(data: JsonObject) -> str:
    if not importlib.util.find_spec("yaml"):
        return json.dumps(data, indent=2)  # which YAML includes
    import yaml

    return str(yaml.safe_dump(data, sort_keys=False))


JSON = Format(_load_json, lambda data: json.dumps(data, indent=2))
YAML = Format(_load_yaml, _dump_yaml)
