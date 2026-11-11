"""Real-world subjects (RQ4). Interface only; modules are chosen in milestone M9.

Decision D10: the CUT unit is a single function. Each selected function gets a workspace with the same
layout as HumanEval (see subjects/workspace.py): `solution.py` holding the module (only the target
function is mutated, via mutmut's `only_mutate` / `do_not_mutate`), `tests_m0/` holding the project's
existing tests for that function, and `meta.json`.
"""

from __future__ import annotations

from pathlib import Path

from mgtg.subjects.workspace import Workspace


def build_workspaces(out_root: Path) -> list[Workspace]:
    """Create one workspace per selected real-world function.

    TODO(M9): propose 5 modules (pure-ish, 100-500 LOC, existing tests, permissive license), wait for
    approval, then fix the function selection rule and implement this.
    """
    raise NotImplementedError("Real-world subjects are selected in milestone M9.")
