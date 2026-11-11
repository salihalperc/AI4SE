"""Helper executed *inside* a finished mutmut project dir (cwd) to dump per-mutant results as JSON.

Run as a separate process (`python -I <this file> <source_path>`) because importing mutmut loads its
configuration from the current working directory. It uses mutmut's own exit-code -> status table and its
own diff function, so the statuses match `mutmut results` and the diffs match `mutmut show`.

Output (stdout): {"mutmut_version": ..., "mutants": [{"name", "exit_code", "status", "diff", "duration_s"}]}
"""

from __future__ import annotations

import json
import sys
from importlib.metadata import version
from pathlib import Path


def main(source_path: str) -> int:
    from mutmut.mutation.diff_apply import get_diff_for_mutant
    from mutmut.stats import status_by_exit_code

    meta = json.loads((Path("mutants") / f"{source_path}.meta").read_text(encoding="utf-8"))
    mutated_source = (Path("mutants") / source_path).read_text(encoding="utf-8")
    durations = meta.get("durations_by_key", {})
    mutants = []
    for name, exit_code in meta["exit_code_by_key"].items():
        mutants.append({
            "name": name,
            "exit_code": exit_code,
            "status": status_by_exit_code[exit_code],
            "diff": get_diff_for_mutant(name, source=mutated_source, path=source_path),
            "duration_s": durations.get(name),
        })
    json.dump({"mutmut_version": version("mutmut"), "mutants": mutants}, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
