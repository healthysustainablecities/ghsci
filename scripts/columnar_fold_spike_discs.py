#!/usr/bin/env python3
"""S2-0 spike: engine == oracle on random sub-regions (discs) of a city; counts detector hand-offs.

PYTHONPATH=src <venv>/bin/python scripts/columnar_fold_spike_discs.py lp 40 [seed]
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import geopandas as gpd
import numpy as np
from shapely.geometry import Point

sys.path.insert(0, str(Path(__file__).resolve().parent))

from columnar_fold_spike import city_inputs, run_oracle  # noqa: E402
from columnar_fold_spike_engine import Fallback, run_engine  # noqa: E402


def main() -> int:
    city, count = sys.argv[1], int(sys.argv[2])
    seed = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    inp = city_inputs(city)
    rng = np.random.default_rng(seed)
    metric = inp["target_crs"]
    outline = gpd.GeoSeries([inp["region"]], crs=4326).to_crs(metric).iloc[0]
    minx, miny, maxx, maxy = outline.bounds
    work = Path(tempfile.gettempdir()) / "columnar_fold_spike" / f"{city}_discs"
    work.mkdir(parents=True, exist_ok=True)
    options = {
        "simplify": True,
        "retain_all": False,
        "connection_threshold": None,
        "dangle_prune_m": 15.0,
    }
    tally = {
        "EQUAL": 0,
        "DIFFERENT": 0,
        "FALLBACK": 0,
        "BOTH_ERROR": 0,
        "MISMATCHED_ERROR": 0,
    }
    for i in range(count):
        centre = Point(rng.uniform(minx, maxx), rng.uniform(miny, maxy))
        radius = float(rng.uniform(250, 3000))
        disc = gpd.GeoSeries(
            [centre.buffer(radius, quad_segs=8).intersection(outline)], crs=metric
        )
        if disc.iloc[0].is_empty:
            continue
        sub = dict(inp, region=disc.to_crs(4326).iloc[0])
        try:
            oracle, oerr = run_oracle(sub, options, work), None
        except Exception as exc:  # noqa: BLE001
            oracle, oerr = (
                None,
                f"{type(exc).__name__}:{getattr(exc, 'error_code', '')}",
            )
        try:
            engine, eerr = run_engine(sub, options, work, lambda *a, **k: None), None
        except Fallback as exc:
            engine, eerr = None, f"FALLBACK {exc}"
        except Exception as exc:  # noqa: BLE001
            engine, eerr = None, f"{type(exc).__name__}:{str(exc)[:40]}"
        if oracle and engine:
            ok = oracle["sha"] == engine["sha"] and oracle["report"] == engine["report"]
            verdict = "EQUAL" if ok else "DIFFERENT"
        elif engine is None and eerr and eerr.startswith("FALLBACK"):
            verdict = "FALLBACK"
        elif oracle is None and engine is None:
            verdict = "BOTH_ERROR" if oerr == eerr else "MISMATCHED_ERROR"
        else:
            verdict = "MISMATCHED_ERROR"
        tally[verdict] += 1
        print(
            f"disc {i:02d} r={radius:6.0f} m  {verdict}  oracle={oerr or oracle['sha'][:8]} engine={eerr or engine['sha'][:8]}",
            flush=True,
        )
    print(tally)
    return 1 if tally["DIFFERENT"] or tally["MISMATCHED_ERROR"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
