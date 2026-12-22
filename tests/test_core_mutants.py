"""Tests added in M8 for mutants that survived mutmut on our own core modules (ast_filter, dto).

Each test checks behaviour that the earlier tests ran but did not assert: the exact text and line number of a
violation (it is sent back to the model as repair feedback), the policy built from the config, near misses of the
`__main__` guard, and the details of the wire schema.
"""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

from mgtg.config import load_config
from mgtg.llm.dto import KillMutantResponse, TestSuiteResponse, _inline, wire_schema
from mgtg.validate.ast_filter import FilterPolicy, Violation, check_code

CONFIG = Path(__file__).resolve().parents[1] / "config.yaml"
PASS = "\n\ndef test_x():\n    pass\n"


@pytest.fixture
def policy() -> FilterPolicy:
    return FilterPolicy.from_config(load_config(CONFIG).validation)


# ------------------------------------------------------------------------------------------ ast_filter

def test_from_config_maps_every_list_to_its_own_field():
    lists = {"allowed_imports": ["a"], "blocked_calls": ["b"], "blocked_attributes": ["c"],
             "blocked_fixtures": ["d"], "allowed_dunder_names": ["__e__"]}
    p = FilterPolicy.from_config(SimpleNamespace(**lists))
    assert p == FilterPolicy(allowed_imports=frozenset({"a"}), blocked_names=frozenset({"b"}),
                             blocked_attributes=frozenset({"c"}), blocked_fixtures=frozenset({"d"}),
                             allowed_dunder_names=frozenset({"__e__"}))


@pytest.mark.parametrize("code, expected", [
    ("import math\nimport os.path" + PASS, Violation("import", "import of 'os.path' is not allowed", 2)),
    ("import math\nfrom os import system" + PASS, Violation("import", "import from 'os' is not allowed", 2)),
    ("import math\nfrom . import x" + PASS, Violation("import", "relative imports are not allowed", 2)),
    ("def test_x():\n    eval('1')\n", Violation("blocked_name", "use of 'eval' is not allowed", 2)),
    ("def test_x():\n    __builtins__\n",
     Violation("dunder_name", "dunder name '__builtins__' is not allowed", 2)),
    ("def test_x():\n    ().__class__\n",
     Violation("dunder_attribute", "dunder attribute '.__class__' is not allowed", 2)),
    ("def test_x(p):\n    p.unlink()\n", Violation("blocked_attribute", "attribute '.unlink' is not allowed", 2)),
    ("def test_x():\n    '{0.__class__}'\n",
     Violation("dunder_string", "string constants containing dunder names are not allowed", 2)),
    ("def test_x(n):\n    getattr(1, n)\n",
     Violation("dynamic_attribute", "getattr() needs a constant string attribute name", 2)),
    ("import math\n\ndef test_x(tmp_path):\n    pass\n",
     Violation("blocked_fixture", "fixture/parameter 'tmp_path' is not allowed", 3)),
    ("import math\nfor i in []:\n    pass" + PASS,
     Violation("top_level", "For statement at module level runs at import time", 2)),
    ("from math import (\n    floor as eval)" + PASS,
     Violation("blocked_name", "alias 'eval' shadows a blocked name", 2)),
], ids=lambda v: v.rule if isinstance(v, Violation) else "")
def test_each_rule_reports_its_exact_text_and_line(policy, code, expected):
    assert check_code(code, policy).violations == (expected,)


def test_syntax_error_reports_the_parser_message_and_line(policy):
    (v,) = check_code("import math\ndef f(:\n    pass\n", policy).violations
    assert v.rule == "syntax" and v.line == 2 and "syntax" in v.detail.lower()


def test_dotted_import_of_an_allowed_package_passes(policy):
    assert check_code("import collections.abc\nfrom collections.abc import Sequence" + PASS, policy).ok


def test_violation_text_has_no_location_without_a_line():
    assert str(Violation("structure", "no test")) == "[structure] no test"
    assert str(Violation("structure", "no test", 4)) == "line 4: [structure] no test"


@pytest.mark.parametrize("condition", [
    "__name__ == 'other'", "__name__ != '__main__'", "__name__ == '__main__' == '__main__'", "x == '__main__'",
    "__name__ == x", "1 == 1", "__name__ < 'a'", "__name__",
])
def test_only_the_exact_main_guard_may_run_at_top_level(policy, condition):
    code = f"x = 1\nif {condition}:\n    x = 2" + PASS
    assert "top_level" in {v.rule for v in check_code(code, policy).violations}


# ------------------------------------------------------------------------------------------------- dto

def test_wire_schema_closes_objects_and_requires_every_property():
    schema = {"type": "object", "title": "T", "properties": {"a": {"type": "string", "minLength": 1}}}
    assert _inline(schema, {}) == {"type": "object", "properties": {"a": {"type": "string"}},
                                   "additionalProperties": False, "required": ["a"]}
    assert _inline({"type": "object"}, {}) == {"type": "object", "additionalProperties": False, "required": []}


def test_wire_schema_leaves_other_types_open():
    assert _inline({"type": "string", "maxLength": 3}, {}) == {"type": "string"}


def test_nested_refs_and_lists_are_inlined_without_changing_the_definitions():
    defs = {"Inner": {"type": "string", "enum": ["a", "b"]},
            "Outer": {"type": "object", "properties": {"i": {"$ref": "#/$defs/Inner"}}}}
    before = copy.deepcopy(defs)
    out = _inline({"type": "array", "items": [{"$ref": "#/$defs/Outer"}]}, defs)
    assert out["items"][0]["properties"]["i"] == {"type": "string", "enum": ["a", "b"]}
    assert defs == before


@pytest.mark.parametrize("model", [TestSuiteResponse, KillMutantResponse])
def test_wire_schema_of_the_real_models_is_closed_at_every_level(model):
    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for v in node.values():
                yield from objects(v)

    found = list(objects(wire_schema(model)))
    assert len(found) == 2                       # the answer itself and GeneratedTest
    assert all(o["additionalProperties"] is False and o["required"] == list(o["properties"]) for o in found)
