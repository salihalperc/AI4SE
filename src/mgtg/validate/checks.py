"""Validation checks for one generated test (M2 step 4, and M1 per D2).

Every check first runs the static filter (parse, AST allowlist, structure) and **does not execute** code
that fails it. Code that passes runs only through the sandbox: a subprocess in a temp copy, with timeout,
CPU and file-size limits and a minimal environment.

- `static_check(code, test_name, policy)`: AST filter plus structure: the file defines a top-level
  `def <test_name>` and no other function or class pytest would collect (`test*` functions, `Test*`
  classes). One generated file is therefore exactly one test (possibly parametrized).
- `passes_on_original(...)`: the test file passes on the original `solution.py`, and `<test_name>` ran
  and passed (for a parametrized test: every case ran and passed).
- `fails_on_mutant(...)`: the test file fails on one mutant. It uses mutmut's trampolined source and
  `MUTANT_UNDER_TEST` through `run_tests_on_mutant`. A timeout on the mutant also counts as a kill,
  consistent with D7 (timeout → killed). Callers check `passes_on_original` first: a test that also fails
  on the original "kills" every mutant and means nothing.
- `is_flaky(...)`: the test file runs n times (default 3) on the original. It is flaky if the per-test
  outcomes are not identical across runs.

`CheckResult.reason` is a short text suitable as repair feedback for the model (M2 step 5).
"""

from __future__ import annotations

import ast
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from mgtg.mutation.runner import run_tests_on_mutant
from mgtg.subjects.workspace import SOLUTION_FILE
from mgtg.validate.ast_filter import FilterPolicy, FilterResult, Violation, check_code
from mgtg.validate.sandbox import PytestRun, run_pytest

GEN_TESTS_DIR = "tests_gen"
CheckStatus = Literal["passed", "failed", "rejected_static", "error", "timeout", "no_tests", "test_missing"]
_REASON_CHARS = 1500


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    status: CheckStatus
    reason: str = ""
    run: PytestRun | None = None
    static: FilterResult | None = None


@dataclass(frozen=True)
class FlakyResult:
    flaky: bool
    runs: list[dict[str, str]] = field(default_factory=list)  # per run: nodeid -> outcome (or {"<status>": ...})
    static: FilterResult | None = None

    @property
    def rejected(self) -> bool:
        return self.static is not None and not self.static.ok


def gen_test_path(test_name: str) -> str:
    """Relative path of a generated test file inside a workspace."""
    return f"{GEN_TESTS_DIR}/{test_name}.py"


def static_check(code: str, test_name: str, policy: FilterPolicy) -> FilterResult:
    result = check_code(code, policy)
    if not result.ok:
        return result
    tree = ast.parse(code)
    funcs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if test_name not in {n.name for n in funcs}:
        return FilterResult((Violation("structure", f"no top-level function named '{test_name}'"),))
    extra: list[Violation] = []
    for n in funcs:
        if n.name.startswith("test") and n.name != test_name:
            extra.append(Violation("structure", f"second test function '{n.name}': put exactly one test "
                                                f"('{test_name}') in the file", n.lineno))
    for n in tree.body:
        if isinstance(n, ast.ClassDef) and n.name.startswith("Test"):
            extra.append(Violation("structure", f"test class '{n.name}': write a plain function "
                                                f"'{test_name}' instead", n.lineno))
    return FilterResult(tuple(extra)) if extra else result


def _stage(workspace: Path, code: str, test_name: str, dest: Path) -> str:
    """Temp workspace: original solution.py plus the single generated test file. Returns its rel path."""
    dest.mkdir(parents=True)
    shutil.copy2(workspace / SOLUTION_FILE, dest / SOLUTION_FILE)
    rel = gen_test_path(test_name)
    (dest / rel).parent.mkdir(parents=True, exist_ok=True)
    (dest / rel).write_text(code, encoding="utf-8")
    return rel


def _reason_from_run(run: PytestRun) -> str:
    if run.status == "timeout":
        return "the test did not finish within the time limit (possible infinite loop or very slow code)"
    failures = [f"{t.nodeid.split('::')[-1]}: {t.message}" for t in run.tests if t.outcome in ("failed", "error")]
    text = "\n".join(failures) if failures else run.output_tail
    return text[-_REASON_CHARS:].strip()


def base_test_name(nodeid: str) -> str:
    """'tests_gen.test_x::test_x[1-2]' -> 'test_x' (strips the module part and parametrize ids)."""
    return nodeid.split("::")[-1].split("[", 1)[0]


def _outcome_of(run: PytestRun, test_name: str) -> str | None:
    """'passed' only if every case of `test_name` passed; None if it did not run at all."""
    outcomes = [t.outcome for t in run.tests if base_test_name(t.nodeid) == test_name]
    if not outcomes:
        return None
    return "passed" if all(o == "passed" for o in outcomes) else next(o for o in outcomes if o != "passed")


def passes_on_original(workspace: str | Path, code: str, test_name: str, policy: FilterPolicy,
                       timeout_s: float, max_file_bytes: int = 64 * 1024 * 1024) -> CheckResult:
    static = static_check(code, test_name, policy)
    if not static.ok:
        return CheckResult(False, "rejected_static", static.reason, static=static)
    with tempfile.TemporaryDirectory(prefix="mgtg_check_") as tmp:
        stage = Path(tmp) / "ws"
        rel = _stage(Path(workspace), code, test_name, stage)
        run = run_pytest(stage, [rel], timeout_s=timeout_s, max_file_bytes=max_file_bytes)
    if run.status != "passed":
        return CheckResult(False, run.status, _reason_from_run(run), run=run, static=static)
    if _outcome_of(run, test_name) != "passed":
        return CheckResult(False, "test_missing", f"pytest did not run a test named '{test_name}'", run=run,
                           static=static)
    return CheckResult(True, "passed", "", run=run, static=static)


def fails_on_mutant(workspace: str | Path, code: str, test_name: str, policy: FilterPolicy,
                    mutated_source: str, mutant_name: str, timeout_s: float) -> CheckResult:
    """ok == True means the test kills the mutant (fails or times out on it)."""
    if not mutant_name:
        raise ValueError("mutant_name must name a mutant (empty means the original code)")
    static = static_check(code, test_name, policy)
    if not static.ok:
        return CheckResult(False, "rejected_static", static.reason, static=static)
    with tempfile.TemporaryDirectory(prefix="mgtg_check_") as tmp:
        stage = Path(tmp) / "ws"
        rel = _stage(Path(workspace), code, test_name, stage)
        run = run_tests_on_mutant(stage, [rel], mutated_source, mutant_name, timeout_s)
    if run.status in ("failed", "timeout"):
        return CheckResult(True, run.status, "", run=run, static=static)
    reason = ("the test passed on the mutant, so it does not distinguish the mutant from the original"
              if run.status == "passed" else _reason_from_run(run))
    return CheckResult(False, run.status, reason, run=run, static=static)


def is_flaky(workspace: str | Path, code: str, test_name: str, policy: FilterPolicy, timeout_s: float,
             n: int = 3, runner: Callable[..., PytestRun] = run_pytest) -> FlakyResult:
    if n < 2:
        raise ValueError("need at least 2 runs to detect flakiness")
    static = static_check(code, test_name, policy)
    if not static.ok:
        return FlakyResult(False, [], static)
    outcomes: list[dict[str, str]] = []
    with tempfile.TemporaryDirectory(prefix="mgtg_flaky_") as tmp:
        stage = Path(tmp) / "ws"
        rel = _stage(Path(workspace), code, test_name, stage)
        for _ in range(n):
            run = runner(stage, [rel], timeout_s=timeout_s)
            per_test = {t.nodeid: t.outcome for t in run.tests} or {f"<{run.status}>": run.status}
            outcomes.append(per_test)
    return FlakyResult(flaky=any(o != outcomes[0] for o in outcomes[1:]), runs=outcomes, static=static)
