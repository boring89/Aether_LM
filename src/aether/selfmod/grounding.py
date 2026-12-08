"""Grounding for self-changes (M23): check what the model wrote against what really exists.

A small model writes code from memory and invents APIs (``calendar.isocalendar``,
``time.struct_time.tm_isoyearweek``). Nothing here runs the model's code:

- ``check`` reads the changed Python files: they must parse, and every name
  taken from a standard-library module must exist in it. A miss comes back
  with the closest real names.
- ``facts`` reads a failing test run. For each ``AttributeError`` /
  ``ImportError`` on a standard-library module or type, it lists the names
  that do exist, so the repair prompt carries facts and not only the error.

Only standard-library modules are imported to look names up, and never the
few that act on import.
"""

from __future__ import annotations

import ast
import builtins
import difflib
import functools
import importlib
import re
import sys
from pathlib import Path

ACT_ON_IMPORT = {"antigravity", "this", "idlelib", "tkinter", "turtle", "turtledemo", "__hello__", "__phello__"}
MAX_NAMES = 40


def stdlib(name: str):
    """The standard-library module ``name``, or None (not stdlib, unsafe to import, or missing)."""
    top = name.split(".")[0]
    if top not in sys.stdlib_module_names or top in ACT_ON_IMPORT or top.startswith("_"):
        return None
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def public(thing) -> list[str]:
    return sorted(n for n in dir(thing) if not n.startswith("_"))


COMMON = ("datetime", "time", "calendar", "os", "os.path", "re", "json", "math", "pathlib", "shutil", "string",
          "itertools", "collections", "functools", "random", "statistics", "textwrap", "unicodedata")


@functools.cache
def elsewhere() -> dict[str, list[str]]:
    """name -> where it really lives, over the commonly used standard-library modules and their classes."""
    index: dict[str, list[str]] = {}
    for module_name in COMMON:
        module = stdlib(module_name)
        if module is None:
            continue
        for name in public(module):
            index.setdefault(name, []).append(f"{module_name}.{name}")
            member = getattr(module, name, None)
            if isinstance(member, type) and getattr(member, "__module__", "") == module.__name__:
                for attr in public(member):
                    index.setdefault(attr, []).append(f"{module_name}.{name}.{attr}")
    return index


def suggest(thing, missing: str, label: str) -> str:
    names = public(thing)
    close = difflib.get_close_matches(missing, names, n=5, cutoff=0.5)
    text = f"{label} has no '{missing}'."
    found = elsewhere().get(missing, [])[:4]
    if found:  # the name is real, the model only put it in the wrong place
        text += f" '{missing}' does exist as: {', '.join(found)}."
    if close:
        text += f" Close names that exist: {', '.join(close)}."
    if len(names) <= MAX_NAMES:
        text += f" All public names: {', '.join(names)}."
    return text


def check_source(relative: str, source: str) -> list[str]:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return [f"{relative}:{exc.lineno}: syntax error: {exc.msg}"]
    problems: list[str] = []
    modules: dict[str, object] = {}  # local name -> stdlib module
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                module = stdlib(alias.name)
                if module is not None:
                    if alias.asname:
                        modules[alias.asname] = module
                    else:
                        modules[alias.name.split(".")[0]] = stdlib(alias.name.split(".")[0])
                elif alias.name.split(".")[0] in sys.stdlib_module_names and \
                        alias.name.split(".")[0] not in ACT_ON_IMPORT and not alias.name.startswith("_"):
                    problems.append(f"{relative}:{node.lineno}: there is no standard-library module '{alias.name}'")
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            module = stdlib(node.module)
            if module is None:
                continue
            for alias in node.names:
                if alias.name == "*":
                    continue
                if hasattr(module, alias.name):
                    inner = stdlib(f"{node.module}.{alias.name}")
                    if inner is not None and inner is getattr(module, alias.name):
                        modules[alias.asname or alias.name] = inner
                elif stdlib(f"{node.module}.{alias.name}") is None:
                    problems.append(f"{relative}:{node.lineno}: " + suggest(module, alias.name, f"module '{node.module}'"))
    # a name that is assigned or a parameter somewhere may shadow the module: leave those alone
    shadowed = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))}
    shadowed |= {a.arg for n in ast.walk(tree) if isinstance(n, ast.arguments)
                 for a in [*n.posonlyargs, *n.args, *n.kwonlyargs, n.vararg, n.kwarg] if a is not None}
    seen = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and isinstance(node.ctx, ast.Load):
            name = node.value.id
            module = modules.get(name)
            if module is None or name in shadowed or (name, node.attr) in seen:
                continue
            if not hasattr(module, node.attr) and stdlib(f"{module.__name__}.{node.attr}") is None:
                seen.add((name, node.attr))
                problems.append(f"{relative}:{node.lineno}: " + suggest(module, node.attr, f"module '{module.__name__}'"))
    return problems


def check(tree: Path, changed: list[str], before: dict[str, str] | None = None) -> list[str]:
    """Problems in the changed Python files that can be seen without running them.

    A finding the file already had before the change is not reported: some real names exist
    only on another platform (``socket.AF_VSOCK``), and old code is not this change's fault."""
    strip = lambda problem: problem.split(": ", 1)[1]
    problems: list[str] = []
    for relative in changed:
        path = tree / relative
        if relative.endswith(".py") and path.is_file():
            old = {strip(p) for p in check_source(relative, (before or {}).get(relative) or "")}
            problems += [p for p in check_source(relative, path.read_text()) if strip(p) not in old]
    return problems


NO_ATTR = re.compile(r"AttributeError: (?:'([\w.]+)' object|module '([\w.]+)'|type object '([\w.]+)') "
                     r"has no attribute '(\w+)'")
NO_NAME = re.compile(r"ImportError: cannot import name '(\w+)' from '([\w.]+)'")


def resolve(dotted: str):
    """A standard-library module, type or builtin by its printed name."""
    if "." not in dotted:
        return getattr(builtins, dotted, None) or stdlib(dotted)
    module_name, _, attr = dotted.rpartition(".")
    whole = stdlib(dotted)
    if whole is not None:
        return whole
    module = stdlib(module_name)
    return getattr(module, attr, None) if module is not None else None


def facts(output: str) -> list[str]:
    """What really exists, for each missing standard-library name in a test run's output."""
    found: list[str] = []
    for match in NO_ATTR.finditer(output):
        obj, module, cls, missing = match.groups()
        dotted = obj or module or cls
        thing = resolve(dotted)
        if thing is not None:
            label = f"module '{dotted}'" if module else f"'{dotted}'"
            found.append(suggest(thing, missing, label))
    for match in NO_NAME.finditer(output):
        missing, module_name = match.groups()
        module = stdlib(module_name)
        if module is not None:
            found.append(suggest(module, missing, f"module '{module_name}'"))
    return list(dict.fromkeys(found))
