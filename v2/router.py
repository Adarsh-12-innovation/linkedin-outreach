"""Deterministic coverage-based resume router (spec 4.2)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from v2.skills import JDSkills

MARGIN = 0.10


@dataclass
class RouteResult:
    file: str
    score: float
    core_cov: float
    missing_core: list = field(default_factory=list)
    runner_up: str | None = None
    runner_up_score: float = 0.0
    reason: str = ""


def _base(path: str) -> str:
    return os.path.basename(path.replace("\\", "/"))


def _is_generated(path: str) -> bool:
    return "resumes/generated/" in path.replace("\\", "/")


def _stats(jd: JDSkills, skills: set) -> tuple:
    total = sum(jd.weights.values())
    score = sum(w for s, w in jd.weights.items() if s in skills) / total if total else 0.0
    core_cov = len(jd.core & skills) / len(jd.core) if jd.core else 1.0
    return core_cov, score


def route(jd: JDSkills, index: dict, latest: str) -> RouteResult:
    if not index:
        raise ValueError("empty resume index")
    stats = {k: _stats(jd, v) for k, v in index.items()}

    others = [k for k in index if k != latest]
    # best by (core_cov, score), then generated variants before others, then name for determinism
    others.sort(key=lambda k: (-stats[k][0], -stats[k][1], 0 if _is_generated(k) else 1, k))

    if latest in index:
        chosen = latest
        if others:
            x = others[0]
            xc, xs = stats[x]
            lc, ls = stats[latest]
            if xc > lc or (xc == lc and xs >= ls + MARGIN - 1e-9):
                chosen = x
        ranked = [chosen] + [k for k in [latest] + others if k != chosen]
    else:
        chosen = others[0]
        ranked = others
    runner = ranked[1] if len(ranked) > 1 else None

    cov, score = stats[chosen]
    missing = sorted(jd.core - index[chosen])
    n = len(jd.core)
    k = n - len(missing)
    reason = f"{_base(chosen)} \u2014 core {k}/{n}"
    if missing:
        reason += f" (missing: {', '.join(missing)})"
    reason += f", overall {score:.2f}"
    runner_score = stats[runner][1] if runner else 0.0
    if runner:
        reason += f"; runner-up {_base(runner)} {runner_score:.2f}"
    return RouteResult(chosen, score, cov, missing, runner, runner_score, reason)
