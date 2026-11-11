"""Run pytest on a workspace in an isolated subprocess.

Isolation (CLAUDE.md rule 6):
- the workspace is copied to a fresh temporary directory; the original is never touched;
- pytest runs in a separate process group with a hard timeout (the whole group is killed on timeout);
- the environment is rebuilt from scratch: no proxy variables, no API keys, HOME/TMPDIR point into the
  temp dir, plugin autoloading is off. Only variables passed in `extra_env` are added
  (e.g. MUTANT_UNDER_TEST for mutmut, decision D14).

This module does not decide whether code is safe to run; the AST filter (validate/ast_filter.py, M4) must
be applied to generated tests before they reach this function. The sandbox is the last line of defence,
not the only one.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

RunStatus = Literal["passed", "failed", "error", "no_tests", "timeout"]
TestOutcomeKind = Literal["passed", "failed", "error", "skipped"]

_OUTPUT_TAIL_CHARS = 4000
# Exit codes documented by pytest: 0 all passed, 1 some failed, 2 interrupted, 3 internal error,
# 4 usage error, 5 no tests collected.
_EXIT_STATUS: dict[int, RunStatus] = {0: "passed", 1: "failed", 5: "no_tests"}


@dataclass(frozen=True)
class TestOutcome:
    nodeid: str
    outcome: TestOutcomeKind
    message: str = ""


@dataclass(frozen=True)
class PytestRun:
    status: RunStatus
    returncode: int | None
    duration_s: float
    tests: list[TestOutcome] = field(default_factory=list)
    output_tail: str = ""

    @property
    def n_passed(self) -> int:
        return sum(t.outcome == "passed" for t in self.tests)

    @property
    def n_failed(self) -> int:
        return sum(t.outcome in ("failed", "error") for t in self.tests)


def build_env(tmp_home: Path, extra_env: dict[str, str] | None = None, python: str = sys.executable) -> dict[str, str]:
    """Minimal environment for the child process. Nothing is inherited from os.environ."""
    env = {
        "PATH": os.pathsep.join([str(Path(python).parent), "/usr/bin", "/bin"]),
        "HOME": str(tmp_home),
        "TMPDIR": str(tmp_home),
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    if extra_env:
        env.update(extra_env)
    return env


def _parse_junit(path: Path) -> list[TestOutcome]:
    if not path.exists():
        return []
    root = ET.parse(path).getroot()
    outcomes: list[TestOutcome] = []
    for case in root.iter("testcase"):
        nodeid = f"{case.get('classname', '')}::{case.get('name', '')}"
        kind: TestOutcomeKind = "passed"
        message = ""
        for tag in ("failure", "error", "skipped"):
            child = case.find(tag)
            if child is not None:
                kind = "failed" if tag == "failure" else tag  # type: ignore[assignment]
                message = (child.get("message") or child.text or "").strip()
                break
        outcomes.append(TestOutcome(nodeid=nodeid, outcome=kind, message=message[:2000]))
    return outcomes


def run_pytest(
    workspace: str | Path,
    test_paths: list[str],
    timeout_s: float,
    extra_env: dict[str, str] | None = None,
    python: str = sys.executable,
) -> PytestRun:
    """Copy `workspace` to a temp dir and run pytest on `test_paths` (relative to the workspace)."""
    workspace = Path(workspace)
    with tempfile.TemporaryDirectory(prefix="mgtg_sandbox_") as tmp_str:
        tmp = Path(tmp_str)
        work = tmp / "ws"
        home = tmp / "home"
        home.mkdir()
        shutil.copytree(workspace, work, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "mutants"))
        ini = tmp / "pytest.ini"  # explicit empty config so no parent pyproject/ini is picked up
        ini.write_text("[pytest]\n", encoding="utf-8")
        junit = tmp / "junit.xml"
        cmd = [
            python, "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "-c", str(ini), "--rootdir", str(work), f"--junitxml={junit}",
            *test_paths,
        ]
        start = time.monotonic()
        proc = subprocess.Popen(
            cmd, cwd=work, env=build_env(home, extra_env, python),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            out, _ = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:  # pragma: no cover - process exited in between
                pass
            out, _ = proc.communicate()
            return PytestRun(
                status="timeout", returncode=None, duration_s=time.monotonic() - start,
                output_tail=out.decode("utf-8", "replace")[-_OUTPUT_TAIL_CHARS:],
            )
        duration = time.monotonic() - start
        return PytestRun(
            status=_EXIT_STATUS.get(proc.returncode, "error"),
            returncode=proc.returncode,
            duration_s=duration,
            tests=_parse_junit(junit),
            output_tail=out.decode("utf-8", "replace")[-_OUTPUT_TAIL_CHARS:],
        )
