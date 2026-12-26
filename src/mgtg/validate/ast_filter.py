"""Static safety filter for generated tests (allowlist, D11).

Generated tests are untrusted code (CLAUDE.md rule 6). This filter is the first layer. The sandbox
(validate/sandbox.py) is the real boundary, so the filter rejects anything it cannot clearly allow
instead of trying to catch every attack.

Rules (each violation is reported with a rule id, a short detail and the line number):
- syntax:            the code must parse.
- import:            only modules in `allowed_imports` (top-level package name); no relative imports.
- blocked_name:      names such as open/eval/exec/compile/__import__/globals/vars may not be used at all,
                     whether called or not (no aliasing like `f = eval`).
- dunder_name:       no dunder names (`__builtins__`, `__loader__`, ...) except those in `allowed_dunder_names`.
- dunder_attribute:  no `x.__anything__`.
- dunder_string:     no string constant containing `__word__`. Covers getattr(x, "__class__"),
                     globals()["__builtins__"], "{0.__class__}".format(x), and string annotations that
                     typing.get_type_hints would eval.
- dynamic_attribute: getattr/setattr/delattr/hasattr need a constant string attribute name and may only be
                     called directly (no `functools.reduce(getattr, ...)`, no aliasing).
- blocked_attribute: attribute names such as write_text/unlink/mkdir/importorskip/system, and (D40) names under
                     which an allowed module exposes a module outside the allowlist (typing.sys,
                     collections._sys, re.enum, ...). Checked in `x.name`, `getattr(x, "name")`,
                     `from m import name` and `case C(name=...)`. The check is on the name, so it also holds
                     when the module was first assigned to another variable.
- blocked_fixture:   test parameters naming filesystem or config fixtures (tmp_path, monkeypatch, request, ...).
- top_level:         at module level only imports, function/class definitions, assignments, docstrings and
                     an `if __name__ == "__main__":` block. Anything else would run at import time.

Known limits (documented for the threat model): the filter does not reason about values at runtime. A
test can still loop forever or allocate memory. Those cases are left to the sandbox (timeout, CPU and
file-size limits).
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

_DUNDER_RE = re.compile(r"__\w+__")
_ATTR_FUNCS = {"getattr", "setattr", "delattr", "hasattr"}


@dataclass(frozen=True)
class FilterPolicy:
    allowed_imports: frozenset[str]
    blocked_names: frozenset[str]
    blocked_attributes: frozenset[str]
    blocked_fixtures: frozenset[str]
    allowed_dunder_names: frozenset[str] = frozenset({"__name__"})

    @classmethod
    def from_config(cls, validation) -> "FilterPolicy":
        return cls(
            allowed_imports=frozenset(validation.allowed_imports),
            blocked_names=frozenset(validation.blocked_calls),
            blocked_attributes=frozenset(validation.blocked_attributes),
            blocked_fixtures=frozenset(validation.blocked_fixtures),
            allowed_dunder_names=frozenset(validation.allowed_dunder_names),
        )


@dataclass(frozen=True)
class Violation:
    rule: str
    detail: str
    line: int | None = None

    def __str__(self) -> str:
        where = f"line {self.line}: " if self.line else ""
        return f"{where}[{self.rule}] {self.detail}"


@dataclass(frozen=True)
class FilterResult:
    violations: tuple[Violation, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return not self.violations

    @property
    def reason(self) -> str:
        """Human-readable reason string (empty if ok). Also used as repair feedback for the model."""
        return "; ".join(str(v) for v in self.violations)


def _is_main_guard(node: ast.stmt) -> bool:
    if not isinstance(node, ast.If):
        return False
    t = node.test
    return (isinstance(t, ast.Compare) and isinstance(t.left, ast.Name) and t.left.id == "__name__"
            and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq) and len(t.comparators) == 1
            and isinstance(t.comparators[0], ast.Constant) and t.comparators[0].value == "__main__")


_TOP_LEVEL_OK = (ast.Import, ast.ImportFrom, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef,
                 ast.Assign, ast.AnnAssign)


def _function_params(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterable[str]:
    a = fn.args
    for arg in (*a.posonlyargs, *a.args, *a.kwonlyargs):
        yield arg.arg
    if a.vararg:
        yield a.vararg.arg
    if a.kwarg:
        yield a.kwarg.arg


def check_code(code: str, policy: FilterPolicy) -> FilterResult:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return FilterResult((Violation("syntax", f"{exc.msg}", exc.lineno),))

    found: list[Violation] = []

    def add(rule: str, detail: str, node: ast.AST | None) -> None:
        found.append(Violation(rule, detail, getattr(node, "lineno", None)))

    def check_attribute(name: str, node: ast.AST) -> None:
        if _DUNDER_RE.fullmatch(name):
            add("dunder_attribute", f"dunder attribute '.{name}' is not allowed", node)
        elif name in policy.blocked_attributes:
            add("blocked_attribute", f"attribute '.{name}' is not allowed", node)

    direct_calls = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}

    for node in tree.body:
        is_docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)
        if not (isinstance(node, _TOP_LEVEL_OK) or is_docstring or _is_main_guard(node)):
            add("top_level", f"{type(node).__name__} statement at module level runs at import time", node)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top not in policy.allowed_imports:
                    add("import", f"import of '{alias.name}' is not allowed", node)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                add("import", "relative imports are not allowed", node)
            elif (node.module or "").split(".")[0] not in policy.allowed_imports:
                add("import", f"import from '{node.module}' is not allowed", node)
            else:
                for alias in node.names:
                    check_attribute(alias.name, node)
        elif isinstance(node, ast.Name):
            if node.id in policy.blocked_names:
                add("blocked_name", f"use of '{node.id}' is not allowed", node)
            elif _DUNDER_RE.fullmatch(node.id) and node.id not in policy.allowed_dunder_names:
                add("dunder_name", f"dunder name '{node.id}' is not allowed", node)
            elif node.id in _ATTR_FUNCS and id(node) not in direct_calls:
                add("dynamic_attribute", f"'{node.id}' may only be called directly", node)
        elif isinstance(node, ast.Attribute):
            check_attribute(node.attr, node)
        elif isinstance(node, ast.MatchClass):
            for name in node.kwd_attrs:
                check_attribute(name, node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if _DUNDER_RE.search(node.value) and node.value not in ("__main__",):
                add("dunder_string", "string constants containing dunder names are not allowed", node)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _ATTR_FUNCS:
                if len(node.args) < 2 or not (isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)):
                    add("dynamic_attribute", f"{node.func.id}() needs a constant string attribute name", node)
                elif node.args[1].value in policy.blocked_attributes:
                    check_attribute(node.args[1].value, node)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for p in _function_params(node):
                if p in policy.blocked_fixtures:
                    add("blocked_fixture", f"fixture/parameter '{p}' is not allowed", node)
        if isinstance(node, ast.alias) and node.asname and node.asname in policy.blocked_names:
            add("blocked_name", f"alias '{node.asname}' shadows a blocked name", node)

    found.sort(key=lambda v: (v.line or 0, v.rule))
    return FilterResult(tuple(found))
