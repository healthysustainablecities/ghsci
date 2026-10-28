#!/usr/bin/env python3
"""S2-0 spike: engine == oracle over the 16 combinations of simplify x retain_all x threshold x prune.

PYTHONPATH=src <venv>/bin/python scripts/columnar_fold_spike_combos.py lp [--bounds-shrink ...]
"""

from __future__ import annotations

import itertools
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from columnar_fold_spike import city_inputs, mark, run_oracle  # noqa: E402
from columnar_fold_spike_engine import Fallback, run_engine  # noqa: E402


def main() -> int:
    city = sys.argv[1]
    inp = city_inputs(city)
    work = Path(tempfile.gettempdir()) / "columnar_fold_spike" / (city + "_combos")
    work.mkdir(parents=True, exist_ok=True)
    verdicts = []
    for simplify, retain_all, threshold, prune in itertools.product(
        (True, False), (False, True), (None, 200), (15.0, None)
    ):
        options = {
            "simplify": simplify,
            "retain_all": retain_all,
            "connection_threshold": threshold,
            "dangle_prune_m": prune,
        }
        label = f"simplify={int(simplify)} retain_all={int(retain_all)} threshold={threshold} prune={prune}"
        try:
            oracle = run_oracle(inp, options, work)
            oracle_error = None
        except Exception as exc:  # noqa: BLE001
            oracle, oracle_error = None, f"{type(exc).__name__}: {exc}"[:120]
        try:
            engine = run_engine(inp, options, work, lambda *a, **k: None)
            engine_error = None
        except Fallback as exc:
            engine, engine_error = None, f"FALLBACK {exc}"
        except Exception as exc:  # noqa: BLE001
            engine, engine_error = None, f"{type(exc).__name__}: {exc}"[:120]
        if oracle and engine:
            ok = oracle["sha"] == engine["sha"] and oracle["report"] == engine["report"]
            verdicts.append(
                (
                    label,
                    "EQUAL" if ok else "DIFFERENT",
                    oracle["sha"][:10],
                    engine["sha"][:10],
                )
            )
        else:
            verdicts.append((label, "ERRORS", str(oracle_error), str(engine_error)))
        mark("combo", combo=label, verdict=verdicts[-1][1], detail=verdicts[-1][2:])
    bad = [v for v in verdicts if v[1] == "DIFFERENT"]
    print(
        f"{len(verdicts)} combinations, {sum(v[1] == 'EQUAL' for v in verdicts)} equal, "
        f"{sum(v[1] == 'ERRORS' for v in verdicts)} errors/fallbacks, {len(bad)} different"
    )
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
