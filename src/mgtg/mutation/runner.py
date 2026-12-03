"""mutmut 3.8.1 wrapper.

Facts this module relies on, checked against mutmut 3.8.1 (see docs/STATUS.md, M2):
- mutmut has no CLI flags for paths. Config comes from `[tool.mutmut]` in pyproject.toml in the cwd. Test
  files must be listed in `also_copy`, otherwise they are not copied into `mutants/`. Test selection
  uses `pytest_add_cli_args_test_selection` (`tests_dir` is deprecated).
- Results live in `mutants/<source>.meta` (JSON, `exit_code_by_key`). Mutant names look like
  `solution.x_<func>__mutmut_<n>`.
- Re-running `mutmut run` in the same dir after tests change keeps stale results (cached by function
  hash). **Every evaluation therefore runs in a fresh temporary copy** (D14).
- When no selected test reaches any mutated code, or mutmut generates no mutants at all (e.g. HumanEval/23
  `return len(string)`), `mutmut run` "stops early" with exit code 1. With zero mutants the meta file is
  empty, so we report status "no_mutants". If mutants exist but none is reached, all exit codes are
  null ("not checked"). We report them as "no_tests", which is what mutmut assigns (exit code 33) when
  only *some* mutants are unreached. D7 maps no_tests to survived.
- Mutant selection at test time is done by the trampoline in `mutants/solution.py`, through the
  env var `MUTANT_UNDER_TEST` (empty string = original code).

Isolation follows CLAUDE.md rule 6: temp dir, own process group with a hard timeout, minimal env.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping

from mgtg.subjects.workspace import SOLUTION_FILE
from mgtg.validate.sandbox import PytestRun, build_env, run_pytest

RunStatus = Literal["ok", "no_mutants", "error", "timeout"]
STOPPED_EARLY_MSG = "could not find any test case for any mutant"
_DUMP_SCRIPT = Path(__file__).with_name("_mutmut_dump.py")
_OUTPUT_TAIL_CHARS = 4000


def normalize_status(raw: str) -> str:
    """mutmut prints statuses with spaces ('no tests'); config.yaml uses underscores ('no_tests')."""
    return raw.strip().replace(" ", "_")


@dataclass(frozen=True)
class Mutant:
    name: str
    status: str                       # mutmut status, normalised (killed, survived, no_tests, timeout, ...)
    outcome: str | None               # status_mapping[status]: "killed" / "survived"; None if unmapped
    diff: str
    exit_code: int | None = None
    duration_s: float | None = None


@dataclass
class MutmutRun:
    status: RunStatus
    wall_clock_s: float
    mutants: list[Mutant] = field(default_factory=list)
    mutated_source: str | None = None   # trampolined solution.py, needed for single-mutant checks
    mutmut_version: str | None = None
    output_tail: str = ""
    note: str = ""

    def by_name(self) -> dict[str, Mutant]:
        return {m.name: m for m in self.mutants}

    def status_counts(self) -> dict[str, int]:
        return dict(Counter(m.status for m in self.mutants))

    def survivors(self) -> list[Mutant]:
        return [m for m in self.mutants if m.outcome == "survived"]


def mutmut_pyproject(test_paths: list[str]) -> str:
    """[tool.mutmut] section for a workspace: mutate only solution.py, copy and select the given tests.

    `also_copy` gets the top-level entry of each test path, because mutmut 3.8.1 cannot copy a single
    file in a subdirectory (it does not create the parent dir). Only the listed files are staged in that
    directory (see `_stage`), and selection still uses the exact paths.
    """
    def arr(items: list[str]) -> str:
        return "[" + ", ".join(json.dumps(i) for i in items) + "]"

    top_level = list(dict.fromkeys(Path(p).parts[0] for p in test_paths))
    return (
        "[tool.mutmut]\n"
        f"source_paths = {arr([SOLUTION_FILE])}\n"
        f"also_copy = {arr(top_level)}\n"
        f"pytest_add_cli_args_test_selection = {arr(test_paths)}\n"
    )


def _stage(workspace: Path, test_paths: list[str], dest: Path) -> None:
    """Copy solution.py and the given test files/dirs (relative to the workspace) into `dest`."""
    dest.mkdir(parents=True)
    shutil.copy2(workspace / SOLUTION_FILE, dest / SOLUTION_FILE)
    for rel in test_paths:
        src = workspace / rel
        if src.is_dir():
            shutil.copytree(src, dest / rel, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        elif src.is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest / rel)
        else:
            raise FileNotFoundError(f"test path {rel!r} not found in {workspace}")
    (dest / "pyproject.toml").write_text(mutmut_pyproject(test_paths), encoding="utf-8")


def _run(cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float) -> tuple[int | None, str, str]:
    """Run in a new process group; on timeout kill the whole group. Returns (returncode|None, stdout, stderr)."""
    proc = subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL, start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout_s)
        return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:  # pragma: no cover
            pass
        out, err = proc.communicate()
        return None, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
    except BaseException:
        # Ctrl+C does not reach the child (own session), so kill its group before re-raising.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:  # pragma: no cover
            pass
        proc.communicate()
        raise


def run_mutmut(
    workspace: str | Path,
    test_paths: list[str],
    timeout_s: float,
    status_mapping: Mapping[str, str],
    max_children: int | None = None,
    python: str = sys.executable,
) -> MutmutRun:
    """Run mutmut on `workspace/solution.py` with the given tests, in a fresh temp copy."""
    workspace = Path(workspace)
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="mgtg_mutmut_") as tmp_str:
        tmp = Path(tmp_str)
        proj = tmp / "proj"
        home = tmp / "home"
        home.mkdir()
        _stage(workspace, test_paths, proj)
        env = build_env(home, python=python)

        cmd = [python, "-m", "mutmut", "run"]
        if max_children is not None:
            cmd += ["--max-children", str(max_children)]
        rc, out, err = _run(cmd, proj, env, timeout_s)
        tail = (out + err)[-_OUTPUT_TAIL_CHARS:]
        if rc is None:
            return MutmutRun(status="timeout", wall_clock_s=time.monotonic() - start, output_tail=tail)
        stopped_early = rc != 0 and STOPPED_EARLY_MSG in (out + err)
        if rc != 0 and not stopped_early:
            return MutmutRun(status="error", wall_clock_s=time.monotonic() - start, output_tail=tail)

        remaining = max(10.0, timeout_s - (time.monotonic() - start))
        rc2, out2, err2 = _run([python, "-I", str(_DUMP_SCRIPT), SOLUTION_FILE], proj, env, remaining)
        if rc2 != 0:
            return MutmutRun(status="error", wall_clock_s=time.monotonic() - start,
                             output_tail=(tail + "\n--- dump ---\n" + out2 + err2)[-_OUTPUT_TAIL_CHARS:])
        dump = json.loads(out2)
        if stopped_early and not dump["mutants"]:
            return MutmutRun(status="no_mutants", wall_clock_s=time.monotonic() - start,
                             mutmut_version=dump["mutmut_version"], output_tail=tail,
                             note="mutmut generated no mutants for this source")
        if stopped_early and any(m["exit_code"] is not None for m in dump["mutants"]):
            return MutmutRun(status="error", wall_clock_s=time.monotonic() - start, output_tail=tail,
                             note="mutmut stopped early but some mutants have results")
        mutants = []
        for m in dump["mutants"]:
            status = "no_tests" if stopped_early else normalize_status(m["status"])
            mutants.append(Mutant(
                name=m["name"], status=status, outcome=status_mapping.get(status), diff=m["diff"],
                exit_code=m["exit_code"], duration_s=m["duration_s"],
            ))
        mutated_source = (proj / "mutants" / SOLUTION_FILE).read_text(encoding="utf-8")
        return MutmutRun(
            status="ok", wall_clock_s=time.monotonic() - start, mutants=mutants,
            mutated_source=mutated_source, mutmut_version=dump["mutmut_version"], output_tail=tail,
            note="no selected test reaches any mutant; all reported as no_tests" if stopped_early else "",
        )


def run_tests_on_mutant(
    workspace: str | Path,
    test_paths: list[str],
    mutated_source: str,
    mutant_name: str,
    timeout_s: float,
    python: str = sys.executable,
) -> PytestRun:
    """Run the given tests against one mutant (or the original if `mutant_name == ""`).

    Uses mutmut's own mechanism: the trampolined source from a previous `run_mutmut` replaces
    solution.py, and `MUTANT_UNDER_TEST` selects the variant. The run goes through the sandbox.
    """
    workspace = Path(workspace)
    with tempfile.TemporaryDirectory(prefix="mgtg_onemutant_") as tmp_str:
        stage = Path(tmp_str) / "stage"
        _stage(workspace, test_paths, stage)
        (stage / SOLUTION_FILE).write_text(mutated_source, encoding="utf-8")
        return run_pytest(stage, test_paths, timeout_s=timeout_s,
                          extra_env={"MUTANT_UNDER_TEST": mutant_name}, python=python)
