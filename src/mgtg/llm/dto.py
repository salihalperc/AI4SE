"""Pydantic DTOs for model output, plus the wire JSON schema sent to the models.

Two schemas exist on purpose:
- the **Pydantic model** is the source of truth and enforces every constraint after the response arrives;
- the **wire schema** (`wire_schema`) is a structural subset (types, properties, required, items,
  additionalProperties, enum, description) with $refs inlined. Constrained decoding in Ollama and in the
  Anthropic API does not support every JSON-Schema keyword (patterns, length limits), so those constraints
  are checked by Pydantic instead of being sent.

A response that fails Pydantic validation is rejected, never executed (CLAUDE.md rule 6).
"""

from __future__ import annotations

import copy
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

MAX_TEST_CODE_CHARS = 8000
MAX_TESTS_PER_SUITE = 10


class _DTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class GeneratedTest(_DTO):
    test_name: str = Field(pattern=r"^test_[A-Za-z0-9_]{1,80}$",
                           description="Name of the pytest function, starting with test_.")
    test_code: str = Field(min_length=1, max_length=MAX_TEST_CODE_CHARS,
                           description="Complete Python source of the test function, including needed imports.")
    target_behavior: str = Field(min_length=1, max_length=500,
                                 description="One sentence: which behaviour of the function this test checks.")


class TestSuiteResponse(_DTO):
    """M1 (initial suite, also M2 step 1) and M1 follow-up calls."""

    __test__ = False  # not a pytest test class despite the name
    tests: list[GeneratedTest] = Field(min_length=1, max_length=MAX_TESTS_PER_SUITE)


class KillMutantResponse(_DTO):
    """M2 step 3: exactly one test aimed at one surviving mutant.

    `analysis` comes first in the schema, so the model writes a short reasoning step (which input makes the
    original and the mutant behave differently) before the test. This is a lightweight chain of thought
    that is stored in the logs.
    """

    analysis: str = Field(min_length=1, max_length=1500,
                          description="Short reasoning: an input where original and mutant give different results.")
    test: GeneratedTest


_WIRE_KEYS = {"type", "properties", "required", "items", "additionalProperties", "enum", "description"}


def _inline(node: Any, defs: dict[str, Any]) -> Any:
    if isinstance(node, dict):
        if "$ref" in node:
            name = node["$ref"].rsplit("/", 1)[-1]
            return _inline(copy.deepcopy(defs[name]), defs)
        out = {}
        for k, v in node.items():
            if k == "properties":
                out[k] = {pk: _inline(pv, defs) for pk, pv in v.items()}
            elif k in _WIRE_KEYS:
                out[k] = _inline(v, defs)
        if out.get("type") == "object":
            out["additionalProperties"] = False
            out["required"] = list(out.get("properties", {}))
        return out
    if isinstance(node, list):
        return [_inline(v, defs) for v in node]
    return node


def wire_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Structural JSON schema for constrained decoding (see module docstring)."""
    full = model.model_json_schema()
    return _inline(full, full.get("$defs", {}))
