"""Common description of a per-CUT workspace, shared by HumanEval and real-world subjects."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

SOLUTION_FILE = "solution.py"
M0_TESTS_DIR = "tests_m0"
META_FILE = "meta.json"


@dataclass(frozen=True)
class Workspace:
    cut_id: str          # e.g. "HumanEval/0"
    root: Path           # workspaces/humaneval/HumanEval_0
    entry_point: str     # name of the function under test

    @property
    def solution_path(self) -> Path:
        return self.root / SOLUTION_FILE

    @property
    def m0_tests_dir(self) -> Path:
        return self.root / M0_TESTS_DIR
