"""Typed loader for config.yaml.

Values that are not decided yet are written as the string "TBD" in config.yaml and stay "TBD" here;
code that needs them (e.g. a paid run) must check `is_tbd` and refuse to continue.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

TBD = "TBD"
MutantOutcome = Literal["killed", "survived"]
MUTMUT_STATUSES = ("killed", "survived", "timeout", "segfault", "suspicious", "no_tests")


def is_tbd(value: object) -> bool:
    return value == TBD


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Budget(_Strict):
    B: int = Field(gt=0)
    k: int = Field(gt=0)
    r: int = Field(ge=0)


class Generation(_Strict):
    temperature: float = Field(ge=0.0, le=2.0)
    seeds: list[int] = Field(min_length=1)
    survivor_selection: Literal["seeded_random"]
    mutmut_rerun: Literal["per_round"]
    keep_missed_target_tests: bool


class OpenModel(_Strict):
    provider: Literal["ollama"]
    model: str
    base_url: str
    num_ctx: int = Field(gt=0)
    ctx_warn_ratio: float = Field(gt=0.0, le=1.0)


class ClosedModel(_Strict):
    provider: Literal["anthropic"]
    model: str  # may be "TBD"
    max_tokens: int = Field(gt=0)


class Models(_Strict):
    open: OpenModel
    closed: ClosedModel


class Price(_Strict):
    input: float | Literal["TBD"]
    output: float | Literal["TBD"]


class Prices(_Strict):
    closed: Price


class Timeouts(_Strict):
    llm_request: float = Field(gt=0)
    test_run: float = Field(gt=0)
    mutmut_run: float = Field(gt=0)


class Mutation(_Strict):
    tool: Literal["mutmut"]
    version: str
    status_mapping: dict[str, MutantOutcome]
    fresh_mutants_dir_per_evaluation: bool

    @model_validator(mode="after")
    def _all_statuses_mapped(self) -> "Mutation":
        missing = set(MUTMUT_STATUSES) - set(self.status_mapping)
        unknown = set(self.status_mapping) - set(MUTMUT_STATUSES)
        if missing or unknown:
            raise ValueError(f"status_mapping missing={sorted(missing)} unknown={sorted(unknown)}")
        return self


class Validation(_Strict):
    flaky_reruns: int = Field(gt=0)
    allowed_imports: list[str] = Field(min_length=1)
    blocked_calls: list[str]
    block_dunder_access: bool


class Analysis(_Strict):
    alpha: float = Field(gt=0.0, lt=1.0)
    min_mutants_N: int = Field(ge=1)


class Paths(_Strict):
    workspaces: str
    results: str


class Config(_Strict):
    budget: Budget
    generation: Generation
    models: Models
    prices_usd_per_mtok: Prices
    timeouts_s: Timeouts
    mutation: Mutation
    validation: Validation
    analysis: Analysis
    paths: Paths


def load_config(path: str | Path = "config.yaml") -> Config:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return Config.model_validate(data)
