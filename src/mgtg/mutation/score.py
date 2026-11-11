"""Mutation score: MS = K / (M - E).

M = number of mutants, K = mutants whose outcome is "killed" (after the status mapping, D7),
E = possibly-equivalent mutants (computed at analysis time across all final runs, D8).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass


class UnmappedStatusError(ValueError):
    pass


@dataclass(frozen=True)
class Score:
    killed: int          # K (never counts a mutant in E)
    total: int           # M
    equivalent: int      # E
    value: float | None  # K / (M - E); None when M - E == 0 (undefined)


def map_statuses(statuses: Mapping[str, str], status_mapping: Mapping[str, str]) -> dict[str, str]:
    """mutant id -> raw mutmut status  ==>  mutant id -> "killed"/"survived". Raises on unknown statuses."""
    unknown = sorted({s for s in statuses.values() if s not in status_mapping})
    if unknown:
        raise UnmappedStatusError(f"no mapping for mutmut status(es): {unknown}")
    return {mid: status_mapping[s] for mid, s in statuses.items()}


def mutation_score(outcomes: Mapping[str, str], equivalent: Iterable[str] = ()) -> Score:
    """`outcomes`: mutant id -> "killed" / "survived". `equivalent`: ids of possibly-equivalent mutants.

    A mutant in `equivalent` must exist in `outcomes` and must not be killed: by definition (D8) E only
    holds mutants that no suite kills, so a killed one means E was computed from different data.
    """
    eq = set(equivalent)
    bad = {o for o in outcomes.values() if o not in ("killed", "survived")}
    if bad:
        raise ValueError(f"outcomes must be 'killed' or 'survived', got {sorted(bad)}")
    missing = eq - set(outcomes)
    if missing:
        raise ValueError(f"equivalent mutants not among the scored mutants: {sorted(missing)}")
    killed_eq = sorted(m for m in eq if outcomes[m] == "killed")
    if killed_eq:
        raise ValueError(f"mutants marked equivalent were killed: {killed_eq}")
    total = len(outcomes)
    killed = sum(o == "killed" for o in outcomes.values())
    denom = total - len(eq)
    return Score(killed=killed, total=total, equivalent=len(eq), value=(killed / denom) if denom else None)
