"""Line and branch coverage of a test suite on `solution.py` (coverage.py through pytest-cov), in the sandbox.

The suite runs once through `validate.sandbox.run_pytest` (temp copy, minimal env, process-group timeout,
resource limits; CLAUDE.md rule 6) with `-p pytest_cov --cov=solution --cov-branch --cov-report=json:...`.
Plugin autoloading is off in the sandbox, so pytest-cov is loaded explicitly. Only `solution.py` is measured.
Numbers come from coverage.py's JSON report (`files["solution.py"]["summary"]`). Coverage is measured on the
original code only; it never influences generation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mgtg.subjects.workspace import SOLUTION_FILE
from mgtg.validate.sandbox import run_pytest

REPORT = "coverage.json"
COV_ARGS = ["-p", "pytest_cov", "--cov=solution", "--cov-branch", "--cov-report=json:{out}/" + REPORT]


def parse_report(text: str) -> dict[str, Any]:
    """Coverage numbers of solution.py from a coverage.py JSON report."""
    files = json.loads(text)["files"]
    key = next((k for k in files if Path(k).name == SOLUTION_FILE), None)
    if key is None:
        return {"status": "no_data", "note": "solution.py not in the coverage report"}
    sm = files[key]["summary"]
    lines, lines_hit = sm["num_statements"], sm["covered_lines"]
    br, br_hit = sm.get("num_branches", 0), sm.get("covered_branches", 0)
    return {"status": "ok", "statements": lines, "covered_statements": lines_hit,
            "line_coverage": lines_hit / lines if lines else None,
            "branches": br, "covered_branches": br_hit, "branch_coverage": br_hit / br if br else None,
            "missing_lines": files[key].get("missing_lines", [])}


def measure(workspace: str | Path, test_paths: list[str], timeout_s: float, max_file_bytes: int = 64 * 1024 * 1024,
            runner=run_pytest) -> dict[str, Any]:
    """Run `test_paths` (relative to the workspace) once on the original code and report coverage of solution.py.
    `status` is ok, no_tests (empty suite: nothing to measure), or the pytest status if no report was written."""
    if not test_paths:
        return {"status": "no_tests", "line_coverage": None, "branch_coverage": None}
    run = runner(workspace, test_paths, timeout_s=timeout_s, max_file_bytes=max_file_bytes, extra_args=COV_ARGS,
                 collect=(REPORT,))
    if REPORT not in run.artifacts:
        return {"status": f"pytest_{run.status}", "line_coverage": None, "branch_coverage": None,
                "output_tail": run.output_tail[-1500:]}
    out = parse_report(run.artifacts[REPORT])
    out["pytest_status"] = run.status   # coverage still counts if some test failed; the status says so
    return out
