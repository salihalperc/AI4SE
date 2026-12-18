"""Shared parts of the M1 and M2 generators: budget, per-test validation + repair, suite files, evaluation.

Budget (D1): `CallBudget` counts every request sent to the model: initial calls, "more" calls, kill-mutant
calls, repair calls and format-repair re-prompts. Before a request the generator checks that at least one
call is left. Format repairs are allowed only while that keeps the total <= B, so B is never exceeded. An answer
cut off at the output cap gets no format repair (D24): it counts as one call, is logged as `truncated`, and the
generator moves on. A refusal (stop reason `refusal`) is handled the same way and logged as `refused` (D32).

Seeds (D22): each request gets its own seed, `call_seed = run_seed * 1000 + call_seq`. With one fixed
seed, a repeated identical prompt (e.g. an M1 "more" call after a failed one) would get the identical
answer again and waste the budget. Derived seeds keep runs reproducible, and M1 and M2 still send the
same first request (same call_seq -> same seed), so their initial suites match.

Per-test pipeline (D2, M2 steps 4-5), identical for M1 and M2:
  1. a name already used in the suite is renamed (AST rename, logged) - not a validity problem;
  2. validate: static check (AST filter + one test per file), passes on the original solution, and for
     M2 also fails on the targeted mutant;
  3. on failure: up to r repair calls, each feeding back the exact rejection reason;
  4. outcome: "accepted"; "accepted_missed_target" (passes on the original but never killed its target,
     kept by D3); or "rejected" (dropped individually).
A missed target (M2 only) is fed back with the entry-point calls taken from the test itself (D26b,
`missed_target_feedback`): "these calls give the same result on the original and the mutant". No extra
execution; if no call can be extracted, the checker's generic reason is sent instead.

Phases (D27): every call and every test record carries the generator phase it belongs to (M2: initial /
targeting / fallback_more; M1: initial / more), and the cell summary counts calls per phase.
Every attempt and the final per-test record are logged (`validation.jsonl`, `tests.jsonl`) for RQ2.
"""

from __future__ import annotations

import ast
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from mgtg.llm.base import LLMClient, LLMResult, RunLogger, Usage
from mgtg.llm.dto import GeneratedTest
from mgtg.llm.prompts import REPAIR_PROMPT, PromptTemplate, load_prompt
from mgtg.mutation.runner import MutmutRun, run_mutmut
from mgtg.mutation.score import map_statuses, mutation_score
from mgtg.subjects.workspace import M0_TESTS_DIR, SOLUTION_FILE
from mgtg.validate import checks
from mgtg.validate.ast_filter import FilterPolicy

T = TypeVar("T", bound=BaseModel)
GEN_ROOT = "gen"   # final suites live in <workspace>/gen/<run_id>/<label>/


class BudgetExhausted(RuntimeError):
    pass


@dataclass
class CallBudget:
    limit: int
    used: int = 0

    @property
    def remaining(self) -> int:
        return self.limit - self.used

    def charge(self, n: int) -> None:
        if self.used + n > self.limit:
            raise BudgetExhausted(f"charging {n} calls would exceed B={self.limit} (used {self.used})")
        self.used += n


@dataclass(frozen=True)
class GenSettings:
    B: int
    k: int
    r: int
    tests_per_call: int
    max_targets_per_mutant: int
    keep_missed_target: bool
    seed: int
    test_timeout_s: float
    mutmut_timeout_s: float
    status_mapping: dict[str, str]
    max_children: int | None
    max_file_bytes: int
    allowed_imports: str
    output_caps: dict[str, int] = field(default_factory=dict)   # D25: purpose group -> max output tokens

    def output_cap_for(self, purpose: str) -> int | None:
        """D25: kill-mutant calls, repair calls, and suite calls (initial / more) each have their own cap."""
        group = "kill" if purpose == "kill_mutant" else "repair" if purpose.startswith("repair") else "suite"
        return self.output_caps.get(group)

    @classmethod
    def from_config(cls, cfg, seed: int, B: int | None = None) -> "GenSettings":
        return cls(
            B=B if B is not None else cfg.budget.B, k=cfg.budget.k, r=cfg.budget.r,
            tests_per_call=cfg.generation.tests_per_call,
            max_targets_per_mutant=cfg.generation.max_targets_per_mutant,
            keep_missed_target=cfg.generation.keep_missed_target_tests, seed=seed,
            test_timeout_s=cfg.timeouts_s.test_run, mutmut_timeout_s=cfg.timeouts_s.mutmut_run,
            status_mapping=dict(cfg.mutation.status_mapping), max_children=cfg.mutation.max_children,
            max_file_bytes=cfg.validation.sandbox_max_file_mb * 1024 * 1024,
            allowed_imports=", ".join(cfg.validation.allowed_imports),
            output_caps=cfg.generation.output_caps.model_dump(),
        )


@dataclass(frozen=True)
class Target:
    """A surviving mutant that an M2 test must kill."""
    name: str
    diff: str
    mutated_source: str


@dataclass
class Attempt:
    attempt: int                  # 0 = first answer, 1..r = repairs
    test_name: str
    status: str                   # accepted | rejected_static | original_<status> | missed_target | no_parse | truncated | refused
    reason: str = ""
    passes_original: bool = False
    kills_target: bool | None = None
    renamed_from: str | None = None
    validation_s: float = 0.0
    feedback: str | None = None   # the error text sent in the repair request that followed this attempt


@dataclass
class TestRecord:
    __test__ = False  # not a pytest test class despite the name
    seq: int
    origin: str                   # initial | more | kill
    call_seq: int                 # which generating call produced it
    target_mutant: str | None
    phase: str = ""               # D27: initial | targeting | fallback_more (M2); initial | more (M1)
    status: str = "rejected"      # accepted | accepted_missed_target | rejected
    final_name: str | None = None
    file: str | None = None       # path relative to the workspace if kept
    n_repairs: int = 0            # repair calls made for this test
    first_attempt_valid: bool = False    # parses, passes AST filter and the original (RQ2)
    final_valid: bool = False
    first_attempt_kills_target: bool | None = None
    final_kills_target: bool | None = None
    final_reason: str = ""
    attempts: list[Attempt] = field(default_factory=list)


@dataclass
class GenContext:
    """Everything one generator cell needs. One context = one (method, model, seed, CUT) cell."""
    workspace: Path
    cut_id: str
    entry_point: str
    client: LLMClient
    policy: FilterPolicy
    settings: GenSettings
    logger: RunLogger
    label: str                                  # e.g. "m1_open_s1"; suite dir = gen/<run_id>/<label>
    run_id: str                                 # unique per run, so runs never share a suite dir
    reference_run: MutmutRun | None = None      # mutant universe for an empty suite (from the M0 run)
    budget: CallBudget = field(init=False)
    usage: Usage = field(default_factory=Usage)
    llm_elapsed_s: float = 0.0                  # measured wall time inside generate() (cache hits ~0)
    validation_s: float = 0.0
    mutmut_s: float = 0.0
    records: list[TestRecord] = field(default_factory=list)
    accepted: dict[str, str] = field(default_factory=dict)   # final test name -> code
    phase: str = "initial"                      # D27: logged with every call and test record
    phase_calls: dict[str, int] = field(default_factory=dict)  # calls charged per phase (incl. repairs)
    _calls: int = 0

    def __post_init__(self) -> None:
        self.workspace = Path(self.workspace)
        for part in (self.run_id, self.label):
            if not re.fullmatch(r"[A-Za-z0-9_-]+", part):
                raise ValueError(f"run_id and label must be plain directory names, got {part!r}")
        self.budget = CallBudget(self.settings.B)
        self._repair = load_prompt(REPAIR_PROMPT)

    # -------------------------------------------------------------------------------------- suite dir
    @property
    def suite_rel(self) -> str:
        return f"{GEN_ROOT}/{self.run_id}/{self.label}"

    @property
    def suite_dir(self) -> Path:
        return self.workspace / self.suite_rel

    def create_suite_dir(self) -> None:
        """Create this cell's suite dir. Raises FileExistsError instead of reusing or deleting an old one."""
        self.suite_dir.mkdir(parents=True, exist_ok=False)

    def suite_files(self) -> list[str]:
        return [f"{self.suite_rel}/{name}.py" for name in sorted(self.accepted)]

    def current_tests_text(self) -> str:
        if not self.accepted:
            return "(no tests yet)"
        return "\n\n".join(f"# file: {name}.py\n{code.rstrip()}" for name, code in sorted(self.accepted.items()))

    # ------------------------------------------------------------------------------------------- LLM
    def call(self, messages: list[dict[str, str]], response_model: type[T], purpose: str,
             prompt: PromptTemplate, context: dict[str, Any] | None = None) -> LLMResult[T]:
        """One budgeted request (+ format repairs that still fit into B)."""
        if self.budget.remaining < 1:
            raise BudgetExhausted("no LLM calls left")
        self._calls += 1
        start = time.monotonic()
        result = self.client.generate(
            messages, response_model, seed=call_seed(self.settings.seed, self._calls), purpose=purpose,
            prompt_name=prompt.name,
            prompt_sha256=prompt.sha256, max_format_repairs=min(self.client.max_format_repairs,
                                                                self.budget.remaining - 1),
            max_output_tokens=self.settings.output_cap_for(purpose),
            context={"cut_id": self.cut_id, "cell": self.label, "call_seq": self._calls,
                     "run_seed": self.settings.seed, "phase": self.phase, **(context or {})},
        )
        self.llm_elapsed_s += time.monotonic() - start
        self.budget.charge(result.n_calls)
        self.phase_calls[self.phase] = self.phase_calls.get(self.phase, 0) + result.n_calls
        u = result.usage
        self.usage.n_calls += u.n_calls
        self.usage.input_tokens += u.input_tokens
        self.usage.output_tokens += u.output_tokens
        self.usage.latency_s += u.latency_s
        self.usage.cached_latency_s += u.cached_latency_s
        self.usage.tokens_unknown |= u.tokens_unknown
        self.usage.n_cached += u.n_cached
        self.usage.n_warnings += u.n_warnings
        self.usage.n_truncated += u.n_truncated
        self.usage.n_timeouts += u.n_timeouts
        self.usage.n_refused += u.n_refused
        return result

    @property
    def call_seq(self) -> int:
        return self._calls

    # ------------------------------------------------------------------------------------ validation
    def validate(self, test: GeneratedTest, attempt: int, target: Target | None) -> tuple[Attempt, str, str]:
        """Returns (attempt record, final test name, final code)."""
        name, code, renamed_from = test.test_name, test.test_code, None
        if name in self.accepted:
            new = unique_name(name, set(self.accepted))
            code, renamed = rename_test(code, name, new)
            if renamed:
                name, renamed_from = new, test.test_name
        start = time.monotonic()
        s = self.settings
        po = checks.passes_on_original(self.workspace, code, name, self.policy, s.test_timeout_s, s.max_file_bytes)
        if not po.ok:
            status = "rejected_static" if po.status == "rejected_static" else f"original_{po.status}"
            att = Attempt(attempt, name, status, po.reason, renamed_from=renamed_from)
        elif target is None:
            att = Attempt(attempt, name, "accepted", passes_original=True, renamed_from=renamed_from)
        else:
            fm = checks.fails_on_mutant(self.workspace, code, name, self.policy, target.mutated_source,
                                        target.name, s.test_timeout_s)
            att = Attempt(attempt, name, "accepted" if fm.ok else "missed_target", fm.reason,
                          passes_original=True, kills_target=fm.ok, renamed_from=renamed_from)
        att.validation_s = round(time.monotonic() - start, 3)
        self.validation_s += att.validation_s
        self.logger.log("validation", {"cell": self.label, "cut_id": self.cut_id, **asdict(att),
                                       "target_mutant": target.name if target else None})
        return att, name, code

    def process_test(self, test: GeneratedTest, base_messages: list[dict[str, str]], raw_text: str,
                     origin: str, call_seq: int, target: Target | None = None) -> TestRecord:
        """Validate one generated test, repair it up to r times, keep or drop it. Logs the record."""
        rec = TestRecord(seq=len(self.records) + 1, origin=origin, call_seq=call_seq,
                         target_mutant=target.name if target else None, phase=self.phase)
        convo = list(base_messages) + [{"role": "assistant", "content": raw_text}]
        current = test
        kept: tuple[Attempt, str, str] | None = None        # best version that passes on the original
        for i in range(self.settings.r + 1):
            att, name, code = self.validate(current, i, target)
            rec.attempts.append(att)
            if att.passes_original and (kept is None or att.status == "accepted"):
                kept = (att, name, code)
            if att.status == "accepted" or i == self.settings.r or self.budget.remaining < 1:
                break
            clause = " and fails on the mutant shown before" if target else ""
            error = att.reason or att.status
            if att.status == "missed_target":
                error = missed_target_feedback(code, self.entry_point, fallback=error)
            att.feedback = error
            msgs = convo + self._repair.render(error=error, test_name=att.test_name,
                                               mutant_clause=clause, entry_point=self.entry_point)
            rec.n_repairs += 1
            res = self.call(msgs, GeneratedTest, purpose=f"repair_{origin}", prompt=self._repair,
                            context={"test_seq": rec.seq, "repair": i + 1,
                                     "target_mutant": target.name if target else None})
            if res.parsed is None:   # D24/D32: a truncated or refused repair answer is not format-repaired either
                rec.attempts.append(Attempt(i + 1, att.test_name, unparsed_status(res), res.error or ""))
                break
            convo = msgs + [{"role": "assistant", "content": res.raw_texts[-1]}]
            current = res.parsed

        first = rec.attempts[0]
        rec.first_attempt_valid = first.passes_original
        rec.first_attempt_kills_target = first.kills_target
        if kept is not None and (kept[0].status == "accepted" or (target is not None and self.settings.keep_missed_target)):
            att, name, code = kept
            rec.status = "accepted" if att.status == "accepted" else "accepted_missed_target"
            rec.final_name, rec.final_valid, rec.final_kills_target = name, True, att.kills_target
            rec.final_reason = att.reason
            self._keep(name, code)
            rec.file = f"{self.suite_rel}/{name}.py"
        else:
            last = rec.attempts[-1]
            rec.status, rec.final_reason = "rejected", f"{last.status}: {last.reason}".strip(": ")
            if target is not None:
                rec.final_kills_target = False
        self.records.append(rec)
        self.logger.log("tests", {"cell": self.label, "cut_id": self.cut_id, **asdict(rec)})
        return rec

    def record_unparsed_call(self, origin: str, call_seq: int, error: str, target: Target | None = None,
                             status: str = "no_parse") -> None:
        """A generating call whose answer never matched the schema: `no_parse` (after format repair) or
        `truncated` (stopped at the output cap; D24, no format repair) or `refused` (D32, no format repair).
        The generator then moves on."""
        rec = TestRecord(seq=len(self.records) + 1, origin=origin, call_seq=call_seq,
                         target_mutant=target.name if target else None, status="rejected", phase=self.phase,
                         final_reason=f"{status}: {error}",
                         final_kills_target=False if target else None,
                         attempts=[Attempt(0, "", status, error)])
        self.records.append(rec)
        self.logger.log("tests", {"cell": self.label, "cut_id": self.cut_id, **asdict(rec)})

    def _keep(self, name: str, code: str) -> None:
        self.accepted[name] = code
        (self.suite_dir / f"{name}.py").write_text(code, encoding="utf-8")

    # ---------------------------------------------------------------------------------------- mutmut
    def mutmut(self, test_paths: list[str] | None = None) -> MutmutRun:
        """mutmut on the current suite (fresh temp dir, D14). Empty suite: every mutant survives."""
        paths = self.suite_files() if test_paths is None else test_paths
        start = time.monotonic()
        try:
            if not paths:
                return all_survive(self.reference_or_m0(), self.settings.status_mapping)
            s = self.settings
            return run_mutmut(self.workspace, [self.suite_rel] if test_paths is None else paths,
                              s.mutmut_timeout_s, s.status_mapping, s.max_children)
        finally:
            self.mutmut_s += time.monotonic() - start

    def reference_or_m0(self) -> MutmutRun:
        if self.reference_run is None:
            s = self.settings
            self.reference_run = run_mutmut(self.workspace, [M0_TESTS_DIR], s.mutmut_timeout_s,
                                            s.status_mapping, s.max_children)
        return self.reference_run


FEEDBACK_MAX_CALLS = 5       # D26b: at most this many entry-point calls are quoted
FEEDBACK_MAX_ARG_CHARS = 40   # an argument longer than this is shortened to its first characters + "..."


def entry_point_calls(code: str, entry_point: str, max_calls: int = FEEDBACK_MAX_CALLS,
                      max_arg_chars: int = FEEDBACK_MAX_ARG_CHARS) -> list[str]:
    """Source text of the calls to `entry_point` in a test, in source order, without duplicates (D26b).

    Matches `f(...)` and `<module>.f(...)`. Long arguments are shortened. Unparseable code gives []. Nothing
    is executed: the calls are read from the AST only.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return []
    nodes = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and (
        (isinstance(n.func, ast.Name) and n.func.id == entry_point)
        or (isinstance(n.func, ast.Attribute) and n.func.attr == entry_point))]
    nodes.sort(key=lambda n: (n.lineno, n.col_offset))

    def short(s: str) -> str:
        return s if len(s) <= max_arg_chars else s[: max_arg_chars - 3] + "..."

    out: list[str] = []
    for n in nodes:
        args = [short(ast.unparse(a)) for a in n.args]
        args += [short(f"{kw.arg}={ast.unparse(kw.value)}" if kw.arg else f"**{ast.unparse(kw.value)}")
                 for kw in n.keywords]
        text = f"{entry_point}({', '.join(args)})"
        if text not in out:
            out.append(text)
        if len(out) == max_calls:
            break
    return out


def missed_target_feedback(code: str, entry_point: str, fallback: str) -> str:
    """D26b: repair message after a missed target, naming the calls that did not distinguish the mutant.
    `fallback` (the checker's generic reason) is returned when no call to the entry point can be extracted."""
    calls = entry_point_calls(code, entry_point)
    if not calls:
        return fallback
    listed = ", ".join(f"`{c}`" for c in calls)
    verb = "gives" if len(calls) == 1 else "give"
    return (f"Your test passed on the mutant too: {listed} {verb} the same result on the original and the "
            "mutant. Choose a different input that reaches the changed line and makes its outcome differ.")


def unparsed_status(res: LLMResult) -> str:
    """Attempt status for an answer that could not be used: `truncated` if it stopped at the output cap (D24),
    `refused` if the model refused (D32), else `no_parse` (after any format repair)."""
    return "truncated" if res.truncated else "refused" if res.refused else "no_parse"


def call_seed(run_seed: int, call_seq: int) -> int:
    """Seed for the call_seq-th generating request of a cell (D22). Format repairs reuse it."""
    if not 1 <= call_seq < 1000:
        raise ValueError("call_seq must be in 1..999")
    return run_seed * 1000 + call_seq


def all_survive(reference: MutmutRun, status_mapping: dict[str, str]) -> MutmutRun:
    """The result an empty suite would get: the reference run's mutants, all with status no_tests.

    mutmut itself refuses to run without tests ("failed to collect stats"), so the mutant universe (names,
    diffs, trampolined source) is taken from a run on the same solution.py. D7 maps no_tests -> survived.
    """
    if reference.status not in ("ok", "no_mutants"):
        return MutmutRun(status="error", wall_clock_s=0.0, note=f"reference run status {reference.status}")
    mutants = [type(m)(name=m.name, status="no_tests", outcome=status_mapping.get("no_tests"), diff=m.diff)
               for m in reference.mutants]
    return MutmutRun(status=reference.status, wall_clock_s=0.0, mutants=mutants,
                     mutated_source=reference.mutated_source, mutmut_version=reference.mutmut_version,
                     note="empty suite: all mutants reported as no_tests (not run)")


def unique_name(name: str, taken: set[str]) -> str:
    i = 2
    while f"{name}_{i}" in taken:
        i += 1
    return f"{name}_{i}"


def rename_test(code: str, old: str, new: str) -> tuple[str, bool]:
    """Rename the top-level function `old` to `new`. Returns (code, renamed). Unparseable code is unchanged."""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code, False
    hit = False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == old:
            node.name, hit = new, True
    return (ast.unparse(tree) + "\n", True) if hit else (code, False)


def score_run(run: MutmutRun, status_mapping: dict[str, str]) -> dict[str, Any]:
    """Mutation-score summary of one mutmut run (no equivalence filtering; E is computed in M7, D8)."""
    out: dict[str, Any] = {"mutmut_status": run.status, "note": run.note,
                           "mutmut_wall_clock_s": round(run.wall_clock_s, 3)}
    if run.status == "no_mutants":
        return {**out, "n_mutants": 0, "n_killed": 0, "ms": None, "status_counts": {}, "mutant_status": {}}
    if run.status != "ok":
        return {**out, "ms": None, "output_tail": run.output_tail[-1500:]}
    statuses = {m.name: m.status for m in run.mutants}
    sc = mutation_score(map_statuses(statuses, status_mapping))
    return {**out, "n_mutants": sc.total, "n_killed": sc.killed, "ms": sc.value,
            "status_counts": run.status_counts(), "mutant_status": statuses}


def cell_summary(ctx: GenContext, method: str, stop_reason: str, wall_s: float, final: dict[str, Any],
                 extra: dict[str, Any] | None = None) -> dict[str, Any]:
    recs = ctx.records
    kept = [r for r in recs if r.status != "rejected"]
    u = ctx.usage
    return {
        "cut_id": ctx.cut_id, "method": method, "cell": ctx.label, "seed": ctx.settings.seed,
        "provider": ctx.client.provider, "model": ctx.client.model,
        "budget": {"B": ctx.settings.B, "k": ctx.settings.k, "r": ctx.settings.r, "calls_used": ctx.budget.used},
        "stop_reason": stop_reason,
        "calls_per_phase": dict(ctx.phase_calls),
        "tests": {
            "generated": len(recs),
            "accepted": sum(r.status == "accepted" for r in recs),
            "accepted_missed_target": sum(r.status == "accepted_missed_target" for r in recs),
            "rejected": sum(r.status == "rejected" for r in recs),
            "kept": len(kept),
            "first_attempt_valid": sum(r.first_attempt_valid for r in recs),
            "final_valid": sum(r.final_valid for r in recs),
            "valid_after_repair": sum(r.final_valid and not r.first_attempt_valid for r in recs),
            "repair_calls": sum(r.n_repairs for r in recs),
            "renamed": sum(any(a.renamed_from for a in r.attempts) for r in recs),
            "reject_reasons": _reason_counts(recs),
        },
        "llm": {"calls": u.n_calls, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
                "tokens_unknown": u.tokens_unknown, "cached_calls": u.n_cached, "calls_with_warnings": u.n_warnings,
                "truncated_calls": u.n_truncated, "timed_out_calls": u.n_timeouts, "refused_calls": u.n_refused,
                "model_latency_s": round(u.latency_s, 3),   # live + cached
                "live_latency_s": round(u.latency_s - u.cached_latency_s, 3),
                "cached_latency_s": round(u.cached_latency_s, 3), "measured_elapsed_s": round(ctx.llm_elapsed_s, 3)},
        "timing": {
            "wall_clock_s": round(wall_s, 3), "validation_s": round(ctx.validation_s, 3),
            "mutmut_s": round(ctx.mutmut_s, 3),
            # Wall clock as if no call had been a cache hit: each hit adds its originally logged latency.
            "uncached_equivalent_s": round(wall_s + u.cached_latency_s, 3),
        },
        "suite_dir": ctx.suite_rel, "suite_files": ctx.suite_files(),
        "final": final,
        **(extra or {}),
        "test_records": [asdict(r) for r in recs],
    }


def _reason_counts(recs: list[TestRecord]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in recs:
        if r.status == "rejected":
            key = r.final_reason.split(":", 1)[0] or "unknown"
            out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items()))


def solution_code(workspace: Path) -> str:
    return (Path(workspace) / SOLUTION_FILE).read_text(encoding="utf-8")
