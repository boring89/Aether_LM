"""Aether's toolbox (12-09): its own Python modules, kept on the host, brought into the workshop VM for every run.

The workshop VM boots from a fresh clone each time (M30), so whatever Aether wrote was gone by the next
boot and nothing could be built over days. The toolbox keeps the modules whose own tests passed, in
``data/toolbox/``; the making drive passes them with every ``VM.Run`` (``files``), so a new program may
``import`` an old one, and an old one may be improved. A module replaced by a better version is kept
in ``.old/``. Only Python source, only names like ``word_count.py``, at most ``limit`` modules.

Nothing here runs code: the host only stores text; running happens in the VM.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import threading
import time
from pathlib import Path

from ..core import AbstractComponent, Result, Schema
from ..security import Risk

NAME = re.compile(r"[a-z][a-z0-9_]{0,40}")


def module_doc(code: str) -> str:
    try:
        return (ast.get_docstring(ast.parse(code)) or "").strip().splitlines()[0][:160]
    except (SyntaxError, IndexError, ValueError):
        return ""


class ToolboxComponent(AbstractComponent):
    name = "Toolbox"
    limit = 60
    max_chars = 20000

    def __init__(self, path: Path):
        super().__init__()
        self.path = Path(path)
        self._lock = threading.Lock()

    def define(self, dmz):
        dmz.capability("Toolbox.List", None, "Aether's own modules: name, what it does, tests passed", Risk.LOW)
        dmz.capability("Toolbox.Files", None, "All of Aether's modules, name -> source, to bring into the VM",
                       Risk.LOW)
        dmz.capability("Toolbox.Keep", Schema.struct(
            name=Schema(str, description="Module name: lowercase letters, digits, _"), code=str,
            title=Schema(str, optional=True), tests=Schema(int, optional=True)),
            "Keep a module whose tests passed in Aether's toolbox (replaces an older version)", Risk.LOW)

    def on_initialize(self):
        (self.path / ".old").mkdir(parents=True, exist_ok=True)

    def _index(self) -> dict:
        try:
            return json.loads((self.path / "index.json").read_text())
        except (OSError, ValueError):
            return {}

    def on_request(self, name, params):
        with self._lock:
            index = self._index()
            if name == "Toolbox.List":
                return Result.completed(source=self.name, value=[
                    {"name": n, **meta} for n, meta in sorted(index.items(), key=lambda kv: kv[1].get("kept", 0))])
            if name == "Toolbox.Files":
                return Result.completed(source=self.name, value={
                    f"{n}.py": (self.path / f"{n}.py").read_text() for n in index if (self.path / f"{n}.py").exists()})
            if name == "Toolbox.Keep":
                module, code = str(params["name"]), str(params["code"])
                if not NAME.fullmatch(module) or len(code) > self.max_chars:
                    return self.reject("INVALID_PARAMS", "a module name like word_count, and at most 20000 characters")
                try:
                    ast.parse(code)
                except SyntaxError as exc:
                    return self.reject("INVALID_PARAMS", f"not valid Python: {exc}")
                replaced = module in index
                if not replaced and len(index) >= self.limit:
                    return self.reject("FULL", f"the toolbox holds {self.limit} modules; improve one instead")
                target = self.path / f"{module}.py"
                if replaced and target.exists():
                    shutil.copy(target, self.path / ".old" / f"{module}.{int(time.time())}.py")
                target.write_text(code)
                index[module] = {"title": str(params.get("title") or "")[:120], "doc": module_doc(code),
                                 "lines": code.count("\n") + 1, "tests": int(params.get("tests") or 0),
                                 "kept": time.time(), "versions": index.get(module, {}).get("versions", 0) + 1}
                (self.path / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=1))
                return Result.completed(source=self.name, value={"name": module, "replaced": replaced,
                                                                 "version": index[module]["versions"]})
        return super().on_request(name, params)
