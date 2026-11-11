"""HumanEval subjects: load the dataset, build one workspace per problem, verify the M0 tests.

Workspace layout (workspaces/humaneval/<HumanEval_N>/; the "/" in the task id is replaced by "_"):
    solution.py              prompt + canonical_solution (the CUT)
    tests_m0/test_reference.py   HumanEval's check(candidate) converted to pytest
    meta.json                task id, entry point, conversion mode, dataset checksum

Conversion of check(candidate):
- "split": check() contains only assert statements (plus docstrings/pass). Each assert becomes its own
  pytest function with `candidate = <entry_point>` bound first. Per-assert tests give finer-grained
  information about which inputs kill which mutants.
- "wrapped": check() has loops, local imports or assignments, so splitting could break data flow. The
  original check() is kept verbatim and called from a single pytest function.
Helper functions that the check uses but that are defined in the prompt (e.g. `poly`, `encode_cyclic`)
are imported from solution.py.
If check() draws from the global `random` state without a seeded random.Random(...) (HumanEval/38, /50,
/53), every converted test starts with `random.seed(<m0_random_seed>)` so M0 is deterministic (deviation
D15 in docs/STATUS.md).

Usage:
    python -m mgtg.subjects.humaneval [--config config.yaml] [--limit N] [--workers N]
"""

from __future__ import annotations

import argparse
import ast
import builtins
import gzip
import hashlib
import json
import os
import platform
import shutil
import sys
import tempfile
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from mgtg.config import load_config
from mgtg.subjects.workspace import M0_TESTS_DIR, META_FILE, SOLUTION_FILE, Workspace
from mgtg.validate.sandbox import run_pytest

ConversionMode = Literal["split", "wrapped"]
M0_TEST_FILE = "test_reference.py"


class Problem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    task_id: str
    prompt: str
    canonical_solution: str
    test: str
    entry_point: str


@dataclass(frozen=True)
class Conversion:
    code: str
    mode: ConversionMode
    n_tests: int
    imported_names: tuple[str, ...]


class DatasetChecksumError(RuntimeError):
    pass


# --------------------------------------------------------------------------------------------- dataset

def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_dataset(path: Path, url: str, expected_sha256: str, timeout_s: float = 60.0) -> Path:
    """Download the dataset if it is missing, then verify its SHA-256. Raises on mismatch."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        with urllib.request.urlopen(url, timeout=timeout_s) as resp, open(tmp, "wb") as out:  # noqa: S310
            shutil.copyfileobj(resp, out)
        tmp.replace(path)
    actual = sha256_of(path)
    if actual != expected_sha256:
        raise DatasetChecksumError(f"{path}: sha256 {actual} != expected {expected_sha256}")
    return path


def load_problems(path: Path) -> list[Problem]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        return [Problem.model_validate_json(line) for line in fh if line.strip()]


def workspace_dirname(task_id: str) -> str:
    return task_id.replace("/", "_")


# ------------------------------------------------------------------------------------------- converter

def solution_source(problem: Problem) -> str:
    return problem.prompt + problem.canonical_solution


def _top_level_bindings(module: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in module.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add((alias.asname or alias.name).split(".")[0])
    return names


def _find_check(module: ast.Module) -> ast.FunctionDef:
    for node in module.body:
        if isinstance(node, ast.FunctionDef) and node.name == "check":
            return node
    raise ValueError("test source has no top-level `def check(...)`")


def _is_noop(stmt: ast.stmt) -> bool:
    return isinstance(stmt, ast.Pass) or (
        isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)
    )


def convert_check_to_pytest(
    test_src: str, entry_point: str, solution_src: str, random_seed: int | None = None
) -> Conversion:
    """Turn HumanEval's `check(candidate)` source into a pytest module importing from solution.py.

    If `random_seed` is given, `import random` is added and each test calls `random.seed(random_seed)`
    before anything else, which fixes the inputs drawn from the global random state.
    """
    test_mod = ast.parse(test_src)
    sol_mod = ast.parse(solution_src)
    check = _find_check(test_mod)
    if len(check.args.args) != 1:
        raise ValueError("check() must take exactly one argument")
    cand = check.args.args[0].arg

    solution_names = _top_level_bindings(sol_mod)
    if entry_point not in solution_names:
        raise ValueError(f"entry point {entry_point!r} is not defined in the solution")
    test_own = _top_level_bindings(test_mod)
    used = {n.id for n in ast.walk(test_mod) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    helpers = (used & solution_names) - test_own - set(dir(builtins)) - {entry_point}
    imported = (entry_point, *sorted(helpers))

    preamble = [ast.unparse(n) for n in test_mod.body if n is not check]
    body = [s for s in check.body if not _is_noop(s)]
    seed_line = "" if random_seed is None else f"    random.seed({int(random_seed)})\n"
    header = [
        '"""HumanEval reference tests (M0), converted from check(candidate) by mgtg.subjects.humaneval."""',
        "",
        *(["import random", ""] if random_seed is not None else []),
        f"from solution import {', '.join(imported)}",
        "",
        *preamble,
    ]

    if body and all(isinstance(s, ast.Assert) for s in body):
        tests = []
        for i, stmt in enumerate(body, start=1):
            tests.append(f"def test_case_{i:03d}():\n{seed_line}    {cand} = {entry_point}\n    {ast.unparse(stmt)}\n")
        code = "\n".join(header) + "\n\n\n" + "\n\n".join(tests)
        mode: ConversionMode = "split"
        n_tests = len(tests)
    else:
        code = (
            "\n".join(header)
            + "\n\n\n" + ast.unparse(check) + "\n\n\n"
            + f"def test_check():\n{seed_line}    check({entry_point})\n"
        )
        mode = "wrapped"
        n_tests = 1
    ast.parse(code)  # the generated module must be valid Python
    return Conversion(code=code, mode=mode, n_tests=n_tests, imported_names=imported)


def check_is_nondeterministic(test_src: str) -> bool:
    """True if check() draws from the global `random` state without a seeded random.Random(...)."""
    mod = ast.parse(test_src)
    uses_random = any(
        (isinstance(n, ast.Import) and any(a.name == "random" for a in n.names))
        or (isinstance(n, ast.ImportFrom) and n.module == "random")
        for n in ast.walk(mod)
    )
    seeded = any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "Random"
        and (n.args or n.keywords)
        for n in ast.walk(mod)
    )
    return uses_random and not seeded


# ----------------------------------------------------------------------------------- build and verify

def build_workspace(
    problem: Problem, out_root: Path, dataset_sha256: str, m0_random_seed: int | None = 0
) -> tuple[Workspace, Conversion]:
    """Create the workspace. `m0_random_seed` is applied only to checks that use unseeded `random`."""
    root = out_root / workspace_dirname(problem.task_id)
    if root.exists():
        shutil.rmtree(root)
    (root / M0_TESTS_DIR).mkdir(parents=True)
    sol = solution_source(problem)
    nondet = check_is_nondeterministic(problem.test)
    seed = m0_random_seed if nondet else None
    conv = convert_check_to_pytest(problem.test, problem.entry_point, sol, random_seed=seed)
    (root / SOLUTION_FILE).write_text(sol, encoding="utf-8")
    (root / M0_TESTS_DIR / M0_TEST_FILE).write_text(conv.code, encoding="utf-8")
    meta = {
        "task_id": problem.task_id,
        "entry_point": problem.entry_point,
        "conversion_mode": conv.mode,
        "n_m0_tests": conv.n_tests,
        "imported_names": list(conv.imported_names),
        "nondeterministic_check": nondet,
        "m0_random_seed": seed,
        "dataset_sha256": dataset_sha256,
    }
    (root / META_FILE).write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return Workspace(cut_id=problem.task_id, root=root, entry_point=problem.entry_point), conv


@dataclass
class VerifyResult:
    task_id: str
    workspace: str
    conversion_mode: ConversionMode
    n_tests_expected: int
    status: str
    n_passed: int
    n_failed: int
    duration_s: float
    nondeterministic_check: bool
    failures: list[dict[str, str]]
    output_tail: str


def verify_workspace(ws: Workspace, conv: Conversion, nondeterministic: bool, timeout_s: float) -> VerifyResult:
    run = run_pytest(ws.root, [M0_TESTS_DIR], timeout_s=timeout_s)
    failures = [{"nodeid": t.nodeid, "message": t.message} for t in run.tests if t.outcome in ("failed", "error")]
    ok = run.status == "passed" and run.n_passed == conv.n_tests
    return VerifyResult(
        task_id=ws.cut_id,
        workspace=str(ws.root),
        conversion_mode=conv.mode,
        n_tests_expected=conv.n_tests,
        status="passed" if ok else run.status,
        n_passed=run.n_passed,
        n_failed=run.n_failed,
        duration_s=round(run.duration_s, 3),
        nondeterministic_check=nondeterministic,
        failures=failures,
        output_tail="" if ok else run.output_tail,
    )


def _versions() -> dict[str, str]:
    import pytest  # local import: only needed for the report

    return {"python": platform.python_version(), "pytest": pytest.__version__, "platform": platform.platform()}


def build_all(config_path: Path, limit: int | None, workers: int) -> dict:
    cfg = load_config(config_path)
    base = config_path.resolve().parent
    src = cfg.subjects.humaneval
    dataset = ensure_dataset(base / src.path, src.url, src.sha256)
    problems = load_problems(dataset)
    if limit is not None:
        problems = problems[:limit]
    out_root = base / cfg.paths.workspaces / "humaneval"
    out_root.mkdir(parents=True, exist_ok=True)

    built = [(p, *build_workspace(p, out_root, src.sha256, src.m0_random_seed)) for p in problems]

    def _verify(item: tuple[Problem, Workspace, Conversion]) -> VerifyResult:
        p, ws, conv = item
        return verify_workspace(ws, conv, check_is_nondeterministic(p.test), cfg.timeouts_s.test_run)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_verify, built))

    for r in results:  # report paths relative to the repo
        r.workspace = os.path.relpath(r.workspace, base)
    passed = [r for r in results if r.status == "passed"]
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "command": " ".join([Path(sys.executable).name, "-m", "mgtg.subjects.humaneval", *sys.argv[1:]]),
        "versions": _versions(),
        "dataset": {"path": src.path, "url": src.url, "sha256": src.sha256, "n_problems_in_file": len(load_problems(dataset))},
        "summary": {
            "n_workspaces": len(results),
            "n_passed": len(passed),
            "n_not_passed": len(results) - len(passed),
            "n_split": sum(r.conversion_mode == "split" for r in results),
            "n_wrapped": sum(r.conversion_mode == "wrapped" for r in results),
            "n_m0_tests_total": sum(r.n_tests_expected for r in results),
            "nondeterministic_checks": [r.task_id for r in results if r.nondeterministic_check],
            "m0_random_seed_applied_to": [r.task_id for r in results if r.nondeterministic_check],
            "m0_random_seed": src.m0_random_seed,
            "verify_wall_clock_s_sum": round(sum(r.duration_s for r in results), 3),
        },
        "not_passed": [
            {"task_id": r.task_id, "status": r.status, "failures": r.failures, "output_tail": r.output_tail}
            for r in results if r.status != "passed"
        ],
        "tasks": [asdict(r) for r in results],
    }
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", type=Path, default=Path("config.yaml"))
    ap.add_argument("--limit", type=int, default=None, help="only the first N problems (for quick checks)")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--out", type=Path, default=None, help="report path (default results/m1_workspaces.json)")
    args = ap.parse_args(argv)

    report = build_all(args.config, args.limit, args.workers)
    cfg = load_config(args.config)
    out = args.out or (args.config.resolve().parent / cfg.paths.results / "m1_workspaces.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkstemp(dir=out.parent, suffix=".tmp")[1])
    tmp.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    tmp.replace(out)

    s = report["summary"]
    print(f"workspaces built: {s['n_workspaces']}  M0 passing on canonical solution: {s['n_passed']}"
          f"  not passing: {s['n_not_passed']}")
    print(f"conversion: split={s['n_split']} wrapped={s['n_wrapped']}  M0 tests total: {s['n_m0_tests_total']}")
    print(f"checks using unseeded random (seeded with random.seed({s['m0_random_seed']})): "
          f"{', '.join(s['nondeterministic_checks']) or 'none'}")
    for item in report["not_passed"]:
        print(f"  NOT PASSED {item['task_id']}: {item['status']}")
        for f in item["failures"][:3]:
            print(f"    {f['nodeid']}: {f['message'][:200]}")
    print(f"report: {os.path.relpath(out)}")
    return 0 if s["n_not_passed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
