# SPDX-License-Identifier: AGPL-3.0-only
"""The type stub for the Rust core (src/chatrecall/_core.pyi) must describe what the module really offers.

Editors and type checkers only see the stub, so a name, attribute or argument that drifts from the Rust code
would mislead them silently. This checks names both ways, each class's attributes and methods, and the
argument names of every function and constructor.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from chatrecall import _core

STUB = Path(__file__).resolve().parent.parent / "src" / "chatrecall" / "_core.pyi"
EXCEPTIONS = {"DatabaseError", "ForgottenChat", "PackageError", "SettingsError", "ToolError", "MoveError"}


def _stub():
    tree = ast.parse(STUB.read_text(encoding="utf-8"))
    names, classes, functions = set(), {}, {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            members, init = set(), None
            for item in node.body:
                if isinstance(item, ast.AnnAssign):
                    members.add(item.target.id)
                elif isinstance(item, ast.FunctionDef):
                    if item.name == "__init__":
                        init = [
                            a.arg
                            for a in [*item.args.posonlyargs, *item.args.args, *item.args.kwonlyargs][1:]
                        ]
                    elif not item.name.startswith("__"):
                        members.add(item.name)
            classes[node.name] = (members, init)
            names.add(node.name)
        elif isinstance(node, ast.FunctionDef):
            functions[node.name] = [
                a.arg for a in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]
            ]
            names.add(node.name)
        elif isinstance(node, ast.AnnAssign):
            names.add(node.target.id)
        elif isinstance(node, ast.Assign) and not node.targets[0].id.startswith("_"):
            names.add(node.targets[0].id)
    return names, classes, functions


def _params(obj) -> list[str]:
    return [p for p in inspect.signature(obj).parameters if p != "self"]


def test_stub_names_match_the_module():
    names, _, _ = _stub()
    real = {n for n in dir(_core) if not n.startswith("_")}
    assert names - real == set(), "in the stub but not the module"
    assert real - names == set(), "in the module but not the stub"


def test_stub_classes_match():
    _, classes, _ = _stub()
    for name, (members, init) in classes.items():
        if name in EXCEPTIONS:
            assert issubclass(getattr(_core, name), Exception)
            continue
        cls = getattr(_core, name)
        real = {a for a in dir(cls) if not a.startswith("__")}
        assert members == real, f"{name}: stub {sorted(members ^ real)} differ"
        if init is not None:
            assert init == _params(cls), f"{name}() arguments"


def test_stub_functions_match():
    _, _, functions = _stub()
    for name, params in functions.items():
        assert params == _params(getattr(_core, name)), f"{name}() arguments"
