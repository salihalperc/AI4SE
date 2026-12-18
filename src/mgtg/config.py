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


class OutputCaps(_Strict):
    """D25: max output tokens per call purpose, the same for both models."""
    suite: int = Field(gt=0)    # m1 suite / m1 more
    kill: int = Field(gt=0)     # m2 kill-mutant
    repair: int = Field(gt=0)   # repair calls


class Generation(_Strict):
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)  # None = provider default (D16)
    seeds: list[int] = Field(min_length=1)
    survivor_selection: Literal["seeded_random"]
    mutmut_rerun: Literal["per_round"]
    keep_missed_target_tests: bool
    tests_per_call: int = Field(default=5, ge=1, le=10)        # tests asked for per M1 suite/more call
    max_targets_per_mutant: int = Field(default=1, ge=1)        # M2: how often one survivor may be targeted
    output_caps: OutputCaps


class SamplingDefaults(_Strict):
    """Sampling defaults as documented by a provider (D16). Logged, never sent. None = not documented."""
    temperature: float | None
    top_p: float | None
    top_k: int | None
    source: str
    retrieved: str
    note: str = ""


class OpenModel(_Strict):
    provider: Literal["ollama"]
    model: str
    base_url: str
    num_ctx: int = Field(gt=0)
    ctx_warn_ratio: float = Field(gt=0.0, le=1.0)
    num_predict: int | None = Field(default=None, gt=0)
    documented_sampling_defaults: SamplingDefaults | None = None


class ClosedModel(_Strict):
    provider: Literal["anthropic"]
    model: str  # may be "TBD"
    max_tokens: int = Field(gt=0)
    thinking: Literal["disabled", "adaptive"] = "disabled"
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    documented_sampling_defaults: SamplingDefaults | None = None


class Models(_Strict):
    open: OpenModel
    closed: ClosedModel


class Price(_Strict):
    input: float | Literal["TBD"]
    output: float | Literal["TBD"]
    # Optional tiered pricing (e.g. Haiku 5.5 charges more when the prompt exceeds a token threshold).
    long_context_threshold_tokens: int | None = Field(default=None, gt=0)
    input_long_context: float | None = None
    output_long_context: float | None = None

    @model_validator(mode="after")
    def _long_context_complete(self) -> "Price":
        fields = (self.long_context_threshold_tokens, self.input_long_context, self.output_long_context)
        if any(f is not None for f in fields) and any(f is None for f in fields):
            raise ValueError("long-context pricing needs threshold, input and output together")
        return self


class Prices(_Strict):
    closed: Price


class Spending(_Strict):
    """Hard cap for paid runs (per output dir, all invocations together)."""
    max_cost_usd: float = Field(gt=0)              # pilots
    experiment_max_cost_usd: float = Field(gt=0)   # D33: main closed-model run (mgtg.experiment.runner)


class Experiment(_Strict):
    """D34: subject sets of the main experiment."""
    dev_set: list[str]
    open_subset_size: int = Field(gt=0)
    open_subset_seed: int
    selection_path: str


class Timeouts(_Strict):
    llm_request: float = Field(gt=0)
    test_run: float = Field(gt=0)
    mutmut_run: float = Field(gt=0)


class Mutation(_Strict):
    tool: Literal["mutmut"]
    version: str
    status_mapping: dict[str, MutantOutcome]
    max_children: int | None = Field(default=None, gt=0)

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
    allowed_dunder_names: list[str] = Field(default_factory=lambda: ["__name__"])
    blocked_attributes: list[str] = Field(default_factory=list)
    blocked_fixtures: list[str] = Field(default_factory=list)
    sandbox_max_file_mb: int = Field(default=64, gt=0)
    sandbox_cpu_margin_s: int = Field(default=5, ge=0)


class Analysis(_Strict):
    alpha: float = Field(gt=0.0, lt=1.0)
    min_mutants_N: int = Field(ge=1)


class HumanEvalSource(_Strict):
    url: str
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    m0_random_seed: int  # D15: seed for M0 checks that use unseeded `random`


class Subjects(_Strict):
    humaneval: HumanEvalSource


class Paths(_Strict):
    workspaces: str
    results: str
    cache: str = "results/cache"


class Config(_Strict):
    budget: Budget
    generation: Generation
    models: Models
    prices_usd_per_mtok: Prices
    spending: Spending
    experiment: Experiment
    timeouts_s: Timeouts
    mutation: Mutation
    validation: Validation
    analysis: Analysis
    subjects: Subjects
    paths: Paths


def load_config(path: str | Path = "config.yaml") -> Config:
    with open(path, encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return Config.model_validate(data)
