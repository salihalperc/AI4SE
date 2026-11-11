"""Record the mutation tool version and its operator list (Papadakis et al. reporting advice).

The operator list is read with `ast` from mutmut's installed `mutation/mutators.py`, not imported,
because importing mutmut loads its configuration from the current directory.
"""

from __future__ import annotations

import ast
import hashlib
from importlib.metadata import version
from importlib.util import find_spec
from pathlib import Path


def mutators_path() -> Path:
    spec = find_spec("mutmut")
    if spec is None or not spec.submodule_search_locations:  # pragma: no cover - mutmut is a pinned dep
        raise RuntimeError("mutmut is not installed")
    return Path(next(iter(spec.submodule_search_locations))) / "mutation" / "mutators.py"


def _assigned_value(module: ast.Module, name: str) -> ast.expr:
    for node in module.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return node.value
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == name:
            assert node.value is not None
            return node.value
    raise KeyError(f"{name} not found in mutators.py")


def _docstring_first_line(module: ast.Module, func: str) -> str:
    for node in module.body:
        if isinstance(node, ast.FunctionDef) and node.name == func:
            doc = ast.get_docstring(node) or ""
            return doc.strip().splitlines()[0] if doc.strip() else ""
    return ""


def operator_info(source: str) -> dict:
    """Parse mutmut's mutators.py source into a JSON-friendly description of its operators."""
    module = ast.parse(source)
    ops_node = _assigned_value(module, "mutation_operators")
    if not isinstance(ops_node, ast.List):
        raise ValueError("mutation_operators is not a list literal")
    operators = []
    for elt in ops_node.elts:
        if not (isinstance(elt, ast.Tuple) and len(elt.elts) == 2):
            raise ValueError(f"unexpected operator entry: {ast.unparse(elt)}")
        node_type, func = (ast.unparse(e) for e in elt.elts)
        operators.append({"node_type": node_type, "operator": func, "doc": _docstring_first_line(module, func)})

    swaps = []
    try:
        mapping = _assigned_value(module, "_operator_mapping")
        if isinstance(mapping, ast.Dict):
            swaps = [f"{ast.unparse(k)} -> {ast.unparse(v)}" for k, v in zip(mapping.keys, mapping.values) if k is not None]
    except KeyError:
        pass
    return {"operators": operators, "operator_swap_table": swaps}


def tool_info() -> dict:
    path = mutators_path()
    source = path.read_text(encoding="utf-8")
    return {
        "tool": "mutmut",
        "version": version("mutmut"),
        "mutators_file_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
        **operator_info(source),
    }
