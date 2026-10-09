"""Scores and composites compute over arrays and return one batch.

Each must return exactly what its row-by-row form returned: the same
features, in the same order, with the same doubles. The row forms are kept
below, verbatim but for their docstrings, as the oracle; the access-score
loop is the kernel body the batch replaced."""

from __future__ import annotations

import math
import random
from collections.abc import Iterable
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

import ghsci.indicators.builtins._kernels as kernels
from ghsci.indicators.builtins._kernels import (
    binary_access_score,
    element_wise_max,
    element_wise_weighted_mean,
    soft_threshold_score,
    sum_components,
    within_city_z_sum,
    z_score_sum_against_benchmark,
)
from ghsci.indicators.builtins._params import AccessScoreParams
from ghsci.indicators.builtins.access_scores import _score_kernel
from ghsci.indicators.idl import IndicatorResultBatch, IndicatorResultRow
from ghsci.indicators.methodology import resolve_methodology

pytestmark = pytest.mark.unit

type CompositeInput = list[Any] | dict[Any, float | None]


# ---- the row-by-row forms, verbatim (oracle) -------------------------------


def old_index_by_feature(
    input_rows_by_alias: dict[str, CompositeInput],
) -> dict[Any, dict[str, float]]:
    by_feature: dict[Any, dict[str, float]] = {}
    for alias, rows in input_rows_by_alias.items():
        if isinstance(rows, dict):
            # Slice 10 fast path: pre-projected dict[FeatureId, float].
            for fid, v in rows.items():
                if v is None:
                    continue
                fv = float(v)
                if not math.isfinite(fv):
                    continue
                by_feature.setdefault(fid, {})[alias] = fv
        else:
            for r in rows:
                v = r.value_numeric
                if v is None:
                    continue
                fv = float(v)
                if not math.isfinite(fv):
                    continue
                by_feature.setdefault(r.feature_id, {})[alias] = fv
    return by_feature


def old_sum_components(
    input_rows_by_alias: dict[str, CompositeInput],
) -> Iterable[IndicatorResultRow]:
    n_aliases = len(input_rows_by_alias)
    by_feature = old_index_by_feature(input_rows_by_alias)
    for feature_id, alias_values in by_feature.items():
        if len(alias_values) < n_aliases:
            continue
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=sum(alias_values.values()),
        )


def old_element_wise_max(
    input_rows_by_alias: dict[str, CompositeInput],
) -> Iterable[IndicatorResultRow]:
    n_aliases = len(input_rows_by_alias)
    by_feature = old_index_by_feature(input_rows_by_alias)
    for feature_id, alias_values in by_feature.items():
        if len(alias_values) < n_aliases:
            continue
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=max(alias_values.values()),
        )


def old_element_wise_weighted_mean(
    input_rows_by_alias: dict[str, CompositeInput],
    *,
    weights: dict[str, float],
) -> Iterable[IndicatorResultRow]:
    if set(weights.keys()) != set(input_rows_by_alias.keys()):
        raise ValueError(
            "old_element_wise_weighted_mean: weights keys "
            f"{sorted(weights.keys())!r} must match input aliases "
            f"{sorted(input_rows_by_alias.keys())!r}"
        )
    for w in weights.values():
        if not math.isfinite(w) or w < 0:
            raise ValueError(
                "old_element_wise_weighted_mean: weights must be finite "
                f"and non-negative, got {w}"
            )
    total_weight = sum(weights.values())
    if total_weight <= 0:
        raise ValueError(
            "old_element_wise_weighted_mean: sum(weights) must be positive"
        )

    n_aliases = len(input_rows_by_alias)
    by_feature = old_index_by_feature(input_rows_by_alias)
    for feature_id, alias_values in by_feature.items():
        if len(alias_values) < n_aliases:
            continue
        numerator = sum(weights[a] * alias_values[a] for a in alias_values)
        yield IndicatorResultRow(
            feature_id=feature_id,
            value=numerator / total_weight,
        )


def old_within_city_z_sum(
    # Values are Pydantic-row lists or a dict-projection (Slice 10);
    # the loop below dispatches on isinstance, so keep this permissive.
    input_rows_by_alias: dict[str, Any],
    *,
    component_aliases: dict[str, str],
) -> Iterable[IndicatorResultRow]:
    if not component_aliases:
        raise ValueError("old_within_city_z_sum: component_aliases must not be empty")
    missing_aliases = [
        alias
        for alias in component_aliases.values()
        if alias not in input_rows_by_alias
    ]
    if missing_aliases:
        raise ValueError(
            "old_within_city_z_sum: component_aliases values "
            f"{sorted(set(missing_aliases))!r} are not present as input "
            f"aliases ({sorted(input_rows_by_alias.keys())!r})"
        )

    component_input_rows = {
        alias: input_rows_by_alias[alias] for alias in component_aliases.values()
    }

    # Pandas semantics for column stats:
    # - None / NaN cells are SKIPPED in mean()/std() (default
    #   skipna=True).
    # - +/-Inf cells PARTICIPATE: mean(... Inf ...) = Inf;
    #   std(... Inf ...) = NaN (because variance = mean((x-Inf)^2)
    #   contains NaN). That degenerate std → every z-score becomes
    #   NaN → entire component contributes 0 in row sum.
    # We mirror that by detecting any Inf in the alias's values and
    # marking the alias's stats as None — same effect as legacy
    # without the Inf arithmetic.
    per_alias_values: dict[str, list[float]] = {
        alias: [] for alias in component_input_rows
    }
    per_alias_per_feature: dict[str, dict[Any, float]] = {
        alias: {} for alias in component_input_rows
    }
    per_alias_has_inf: dict[str, bool] = {
        alias: False for alias in component_input_rows
    }
    # Universe of feature_ids encountered across all aliases — we
    # emit one row per feature_id (pandas's full row index of the
    # joined dataframe).
    all_feature_ids: set[Any] = set()

    for alias, rows in component_input_rows.items():
        # Slice 10: support both Pydantic-row lists and dict-projection.
        if isinstance(rows, dict):
            iterator = ((fid, v if v is None else float(v)) for fid, v in rows.items())
        else:
            iterator = ((r.feature_id, r.value_numeric) for r in rows)
        for feature_id, v in iterator:
            all_feature_ids.add(feature_id)
            if v is None:
                continue
            fv = float(v)
            if math.isnan(fv):
                continue  # NaN: pandas skips in stats AND row sum
            if math.isinf(fv):
                # Inf participates in pandas mean (yields Inf) and
                # poisons std (NaN). Track so we can mark stats=None.
                # Don't store the value in per_alias_per_feature —
                # it would otherwise feed (Inf - mean)/sd → NaN
                # downstream, which we want to skip in the row sum.
                per_alias_has_inf[alias] = True
                continue
            per_alias_values[alias].append(fv)
            per_alias_per_feature[alias][feature_id] = fv

    # Per-component stats; None means "z-score for this component
    # is NaN for every feature" (matches pandas constant-column,
    # too-few-values, and Inf-poisoned cases).
    stats_per_alias: dict[str, dict[str, float] | None] = {}
    for alias, values in per_alias_values.items():
        if per_alias_has_inf[alias]:
            # Inf in column → pandas std yields NaN → all z-scores NaN.
            stats_per_alias[alias] = None
            continue
        n = len(values)
        if n < 2:
            stats_per_alias[alias] = None
            continue
        mean = sum(values) / n
        # Sample standard deviation (ddof=1) — pandas default.
        var = sum((x - mean) ** 2 for x in values) / (n - 1)
        sd = math.sqrt(var)
        if sd <= 0:
            # Constant column → undefined z-score → NaN per pandas.
            stats_per_alias[alias] = None
            continue
        stats_per_alias[alias] = {"mean": mean, "sd": sd}

    # Per feature: sum of finite z-scores across components.
    # Pandas .sum(axis=1) default is skipna=True, min_count=0:
    # NaN cells skip; all-NaN row sums to 0.0.
    for feature_id in all_feature_ids:
        z_sum = 0.0
        for alias in component_aliases.values():
            stats = stats_per_alias.get(alias)
            if stats is None:
                continue  # z-score for this component is NaN
            v = per_alias_per_feature[alias].get(feature_id)
            if v is None:
                continue  # this feature's value for this alias is NaN
            z_sum += (v - stats["mean"]) / stats["sd"]
        yield IndicatorResultRow(feature_id=feature_id, value=z_sum)


def old_z_score_sum_against_benchmark(
    input_rows_by_alias: dict[str, CompositeInput],
    *,
    benchmark_obs: list[Any],
    component_aliases: dict[str, str],
) -> Iterable[IndicatorResultRow]:
    if not component_aliases:
        raise ValueError(
            "old_z_score_sum_against_benchmark: component_aliases must not be empty"
        )
    missing_aliases = [
        alias
        for alias in component_aliases.values()
        if alias not in input_rows_by_alias
    ]
    if missing_aliases:
        raise ValueError(
            f"old_z_score_sum_against_benchmark: component_aliases values "
            f"{sorted(set(missing_aliases))!r} are not present as input "
            f"aliases ({sorted(input_rows_by_alias.keys())!r})"
        )
    if not benchmark_obs:
        raise ValueError(
            "old_z_score_sum_against_benchmark: no benchmark observations "
            "(walkability bootstrap must run before this indicator)"
        )

    # Filter to rows whose shape matches the bootstrap contract:
    # value_type='object' + dict value_json. Without this, a stale
    # current numeric row (e.g. from a project that ran an older
    # version of the bootstrap before the suffix→composite refactor)
    # OR a duplicate benchmark feature with its own current row
    # could yield multiple matches; selecting [0] would either fail
    # loud OR silently consume stale stats. Per architecture's
    # planner contract, ambiguous benchmark state is a project-
    # config error, not something to paper over by picking one.
    valid_rows = [
        obs
        for obs in benchmark_obs
        if getattr(obs, "value_type", None) == "object"
        and isinstance(getattr(obs, "value_json", None), dict)
    ]
    if not valid_rows:
        raise ValueError(
            "old_z_score_sum_against_benchmark: no benchmark observation "
            "has value_type='object' with dict value_json (got "
            f"{len(benchmark_obs)} benchmark row(s) — bootstrap may "
            "be stale or unrun)"
        )
    if len(valid_rows) > 1:
        raise ValueError(
            "old_z_score_sum_against_benchmark: ambiguous benchmark — "
            f"found {len(valid_rows)} current composite observations "
            "for attribute_key='walkability_z_reference'. Project "
            "should have exactly one benchmark feature with one "
            "current composite observation; multiple suggests a "
            "duplicate benchmark feature or stale rows that "
            "bulk_upsert_current_observations did not retire."
        )
    raw = valid_rows[0].value_json

    bench: dict[str, dict[str, float]] = {}
    for component, stats in raw.items():
        if not isinstance(stats, dict):
            continue
        m_raw = stats.get("mean")
        s_raw = stats.get("sd")
        if not isinstance(m_raw, int | float) or not isinstance(s_raw, int | float):
            continue
        m = float(m_raw)
        s = float(s_raw)
        if not (math.isfinite(m) and math.isfinite(s)):
            continue
        bench[component] = {"mean": m, "sd": s}

    for component in component_aliases:
        stats = bench.get(component)
        if stats is None:
            raise ValueError(
                f"old_z_score_sum_against_benchmark: benchmark value_json "
                f"missing mean+sd for component={component!r}"
            )
        if stats["sd"] <= 0:
            raise ValueError(
                f"old_z_score_sum_against_benchmark: benchmark sd for "
                f"component={component!r} must be positive, got {stats['sd']}"
            )

    n_components = len(component_aliases)
    component_input_rows = {
        alias: input_rows_by_alias[alias] for alias in component_aliases.values()
    }
    by_feature = old_index_by_feature(component_input_rows)
    for feature_id, alias_values in by_feature.items():
        if len(alias_values) < n_components:
            continue
        z_sum = sum(
            (alias_values[component_aliases[component]] - bench[component]["mean"])
            / bench[component]["sd"]
            for component in component_aliases
        )
        yield IndicatorResultRow(feature_id=feature_id, value=z_sum)


# ---- fixtures ---------------------------------------------------------------

# Summed in this order these give a different double than reversed or sorted:
# the builtin sum compensates ordinary rounding, not cancelling giants.
_ORDER_SENSITIVE = [7.0, 1e16, -1e16, 1 / 3, 1 / 3]
# One feature's values across four aliases, likewise: 2**53 in this order,
# 2**53 + 2 reversed.
_ACROSS_ALIASES = [2.0**53, 1e-16, 1.0, 1e-16]


def _value(rng: random.Random) -> float | None:
    roll = rng.random()
    if roll < 0.04:
        return None
    if roll < 0.06:
        return rng.choice([math.nan, math.inf, -math.inf])
    if roll < 0.3:
        return rng.choice([0.0, 1.0, 0.5, 2.0, -0.0])
    return rng.uniform(-1, 1) * 10.0 ** rng.randint(-6, 8)


def _ids(rng: random.Random, n: int) -> list[UUID]:
    return [UUID(int=rng.getrandbits(128)) for _ in range(n)]


def _same_keys(seed: int, aliases: tuple[str, ...]) -> dict[str, CompositeInput]:
    """Dicts over the same keys in the same order — the array path."""
    rng = random.Random(seed)
    ids = _ids(rng, 3000)
    inputs: dict[str, CompositeInput] = {}
    for alias in aliases:
        values = {fid: _value(rng) for fid in ids}
        # finite in no alias for a few features, order-sensitive stats
        for fid, v in zip(ids[100:105], _ORDER_SENSITIVE, strict=True):
            values[fid] = v
        values[ids[200]] = _ACROSS_ALIASES[len(inputs) % len(_ACROSS_ALIASES)]
        # a tie between zeros: the builtin max keeps the first of equals
        values[ids[201]] = [-0.0, 0.0, -1.0, 0.0][len(inputs) % 4]
        inputs[alias] = values
    return inputs


def _mixed_keys(seed: int, aliases: tuple[str, ...]) -> dict[str, CompositeInput]:
    """Different subsets in different orders, and row lists with repeated
    feature ids (the last finite value wins) — the fallback path."""
    rng = random.Random(seed)
    ids = _ids(rng, 1500)
    inputs: dict[str, CompositeInput] = {}
    for n, alias in enumerate(aliases):
        chosen = rng.sample(ids, 1200)
        if n % 2:
            rows = [
                SimpleNamespace(feature_id=f, value_numeric=_value(rng)) for f in chosen
            ]
            rows += [
                SimpleNamespace(feature_id=f, value_numeric=_value(rng))
                for f in rng.sample(chosen, 50)
            ]
            inputs[alias] = rows
        else:
            inputs[alias] = {fid: _value(rng) for fid in chosen}
    return inputs


def _exact(value: Any) -> Any:
    """The double's bits, so that 0.0 and -0.0 differ."""
    return float(value).hex() if isinstance(value, float) else value


def _rows(rows: Iterable[IndicatorResultRow]) -> list[tuple[Any, Any]]:
    return [(r.feature_id, _exact(r.value)) for r in rows]


def _batch(batch: IndicatorResultBatch) -> list[tuple[Any, Any]]:
    assert isinstance(batch, IndicatorResultBatch)
    return [
        (fid, _exact(value))
        for fid, value in zip(batch.feature_ids, batch.values, strict=True)
    ]


_THREE = ("fresh_food_market", "convenience", "pt_any")
_FOUR = (*_THREE, "public_open_space_any")
_FIXTURES = [
    pytest.param(_same_keys, id="same-keys"),
    pytest.param(_mixed_keys, id="mixed-keys"),
]


# ---- element-wise composites ------------------------------------------------


@pytest.mark.parametrize("fixture", _FIXTURES)
@pytest.mark.parametrize("aliases", [_THREE, _FOUR], ids=["three", "four"])
@pytest.mark.parametrize("seed", [1, 2])
def test_sum_components(fixture: Any, aliases: tuple[str, ...], seed: int) -> None:
    """Four aliases include the planted feature whose sum depends on their
    order; with three, the builtin sum happens not to depend on it."""
    inputs = fixture(seed, aliases)
    assert _batch(sum_components(inputs)) == _rows(old_sum_components(inputs))


@pytest.mark.parametrize("fixture", _FIXTURES)
@pytest.mark.parametrize("seed", [1, 2])
def test_element_wise_max(fixture: Any, seed: int) -> None:
    inputs = fixture(seed, ("osm", "gtfs", "third"))
    assert _batch(element_wise_max(inputs)) == _rows(old_element_wise_max(inputs))
    one = {"osm": inputs["osm"]}
    assert _batch(element_wise_max(one)) == _rows(old_element_wise_max(one))
    assert _batch(element_wise_max({})) == _rows(old_element_wise_max({}))


@pytest.mark.parametrize("fixture", _FIXTURES)
@pytest.mark.parametrize(
    "weights",
    [
        {
            "fresh_food_market": 0.25,
            "convenience": 0.25,
            "pt_any": 0.25,
            "public_open_space_any": 0.25,
        },
        {
            "fresh_food_market": 0.1,
            "convenience": 0.7,
            "pt_any": 1 / 3,
            "public_open_space_any": 0.0,
        },
    ],
)
def test_element_wise_weighted_mean(fixture: Any, weights: dict[str, float]) -> None:
    inputs = fixture(3, _FOUR)
    assert _batch(element_wise_weighted_mean(inputs, weights=weights)) == _rows(
        old_element_wise_weighted_mean(inputs, weights=weights)
    )


# ---- walkability ------------------------------------------------------------

_COMPONENTS = {
    "pop_density": "pop_density",
    "intersection_density": "intersection_density",
    "daily_living": "daily_living",
}


@pytest.mark.parametrize("fixture", _FIXTURES)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_within_city_z_sum(fixture: Any, seed: int) -> None:
    """Features in set order, stats from the builtin sum and ``** 2``."""
    inputs = fixture(seed, tuple(_COMPONENTS.values()))
    assert _batch(within_city_z_sum(inputs, component_aliases=_COMPONENTS)) == _rows(
        old_within_city_z_sum(inputs, component_aliases=_COMPONENTS)
    )


def test_within_city_z_sum_degenerate_components() -> None:
    """A constant component, a one-value component and an infinite one each
    contribute nothing; two components may share an alias."""
    rng = random.Random(9)
    ids = _ids(rng, 400)
    inputs: dict[str, CompositeInput] = {
        "constant": dict.fromkeys(ids, 2.5),
        "single": {fid: (1.0 if i == 0 else None) for i, fid in enumerate(ids)},
        "infinite": {
            fid: (math.inf if i == 7 else rng.random()) for i, fid in enumerate(ids)
        },
        "fine": {fid: rng.random() for fid in ids},
    }
    aliases = {
        "a": "constant",
        "b": "single",
        "c": "infinite",
        "d": "fine",
        "e": "fine",
    }
    assert _batch(within_city_z_sum(inputs, component_aliases=aliases)) == _rows(
        old_within_city_z_sum(inputs, component_aliases=aliases)
    )


def test_within_city_stats_are_summed_in_input_order() -> None:
    """A component whose builtin ``sum`` changes with the order of its terms:
    stats summed in any other order than the input's change every z-score."""
    rng = random.Random(3)
    ids = _ids(rng, len(_ORDER_SENSITIVE))
    assert sum(_ORDER_SENSITIVE) != sum(reversed(_ORDER_SENSITIVE))
    assert sum(_ORDER_SENSITIVE) != sum(sorted(_ORDER_SENSITIVE))
    inputs: dict[str, CompositeInput] = {
        "pop_density": dict(zip(ids, _ORDER_SENSITIVE, strict=True)),
        "intersection_density": {fid: rng.random() for fid in ids},
        "daily_living": {fid: rng.random() for fid in ids},
    }
    assert _batch(within_city_z_sum(inputs, component_aliases=_COMPONENTS)) == _rows(
        old_within_city_z_sum(inputs, component_aliases=_COMPONENTS)
    )


# Found by search: summed in another order, the statistics of this column
# move some z-score, not merely the mean's last bit.
_Z_ORDER_SENSITIVE = [1e-16, 2.0**-30, 1.5333333333333332, 1e-16, 1e16, -1e16, 1e-16]


def test_z_scores_depend_on_the_stats_summation_order() -> None:
    rng = random.Random(4)
    ids = _ids(rng, len(_Z_ORDER_SENSITIVE))
    comp = {"pop_density": "pop_density"}

    def z(values: dict[Any, float | None]) -> dict[Any, float]:
        out = old_within_city_z_sum({"pop_density": values}, component_aliases=comp)
        return {r.feature_id: r.value for r in out}

    forward = z(dict(zip(ids, _Z_ORDER_SENSITIVE, strict=True)))
    backward = z(dict(zip(ids[::-1], _Z_ORDER_SENSITIVE[::-1], strict=True)))
    assert forward != backward, "the column no longer shows its summation order"
    inputs: dict[str, CompositeInput] = {
        "pop_density": dict(zip(ids, _Z_ORDER_SENSITIVE, strict=True)),
        "intersection_density": {fid: rng.random() for fid in ids},
        "daily_living": {fid: rng.random() for fid in ids},
    }
    assert _batch(within_city_z_sum(inputs, component_aliases=_COMPONENTS)) == _rows(
        old_within_city_z_sum(inputs, component_aliases=_COMPONENTS)
    )


# Found by search: its builtin sum is not its correctly rounded sum, and the
# difference reaches the z-scores (the other components are held constant, so
# contribute nothing and mask nothing).
_SUM_NOT_FSUM = [7.0, 1.0, -1e16, 1.0, 1e16, 1e-16, -1e16, 1e-16]


def test_the_stats_use_the_builtin_sum() -> None:
    assert sum(_SUM_NOT_FSUM) != math.fsum(_SUM_NOT_FSUM)
    rng = random.Random(6)
    ids = _ids(rng, len(_SUM_NOT_FSUM))
    inputs: dict[str, CompositeInput] = {
        "pop_density": dict(zip(ids, _SUM_NOT_FSUM, strict=True)),
        "intersection_density": dict.fromkeys(ids, 1.0),
        "daily_living": dict.fromkeys(ids, 2.0),
    }
    assert _batch(within_city_z_sum(inputs, component_aliases=_COMPONENTS)) == _rows(
        old_within_city_z_sum(inputs, component_aliases=_COMPONENTS)
    )


def test_the_variance_squares_with_pow() -> None:
    """``(x - mean) ** 2`` calls the platform's ``pow``, which on some (macOS
    arm64) disagrees with ``x * x`` in the last bit for ~0.1% of doubles. A
    column whose deviations are such a value shows the difference; where
    ``pow`` is exact the two are the same and this pins nothing more."""
    rng = random.Random(8)
    x = next(
        (y for y in (rng.uniform(0, 1e4) for _ in range(100_000)) if y**2 != y * y),
        3593.7204408485936,
    )
    ids = _ids(rng, 2)
    inputs: dict[str, CompositeInput] = {
        "pop_density": dict(zip(ids, [x, -x], strict=True)),
        "intersection_density": {fid: rng.random() for fid in ids},
        "daily_living": {fid: rng.random() for fid in ids},
    }
    assert _batch(within_city_z_sum(inputs, component_aliases=_COMPONENTS)) == _rows(
        old_within_city_z_sum(inputs, component_aliases=_COMPONENTS)
    )


def test_walkability_features_come_out_in_set_order() -> None:
    """The rollup downstream sums children in this order. It is the order of
    a set grown one id at a time — not ``set(ids_dict)``, which presizes its
    table and iterates differently — so it must differ from the input's."""
    inputs = _same_keys(1, tuple(_COMPONENTS.values()))
    grown: set[Any] = set()
    for fid in inputs["pop_density"]:
        grown.add(fid)
    ids = within_city_z_sum(inputs, component_aliases=_COMPONENTS).feature_ids
    assert list(ids) == list(grown)
    assert list(ids) != list(inputs["pop_density"])
    assert list(ids) != list(set(inputs["pop_density"]))  # type: ignore[arg-type]


def _benchmark(**stats: tuple[float, float]) -> list[Any]:
    return [
        SimpleNamespace(
            value_type="object",
            value_json={name: {"mean": m, "sd": s} for name, (m, s) in stats.items()},
        )
    ]


@pytest.mark.parametrize("fixture", _FIXTURES)
def test_z_score_sum_against_benchmark(fixture: Any) -> None:
    inputs = fixture(4, tuple(_COMPONENTS.values()))
    bench = _benchmark(
        pop_density=(1234.5, 987.25),
        intersection_density=(88.0, 31.7),
        daily_living=(1.3, 0.9),
    )
    assert _batch(
        z_score_sum_against_benchmark(
            inputs, benchmark_obs=bench, component_aliases=_COMPONENTS
        )
    ) == _rows(
        old_z_score_sum_against_benchmark(
            inputs, benchmark_obs=bench, component_aliases=_COMPONENTS
        )
    )
    shared = {
        "pop_density": "pop_density",
        "intersection_density": "pop_density",
        "daily_living": "daily_living",
    }
    assert _batch(
        z_score_sum_against_benchmark(
            inputs, benchmark_obs=bench, component_aliases=shared
        )
    ) == _rows(
        old_z_score_sum_against_benchmark(
            inputs, benchmark_obs=bench, component_aliases=shared
        )
    )


def test_per_feature_sums_follow_alias_order() -> None:
    """The planted feature sums to a different double in any other alias
    order, so the weighted-mean test above pins the order."""
    weighted = [0.25 * v for v in _ACROSS_ALIASES]
    assert sum(weighted) != sum(reversed(weighted))
    inputs = _same_keys(1, _FOUR)
    ids = list(inputs["fresh_food_market"])
    assert [inputs[a][ids[200]] for a in _FOUR] == _ACROSS_ALIASES  # type: ignore[call-overload]


def test_the_same_keys_fixture_takes_the_array_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unused(_inputs: Any) -> Any:
        raise AssertionError("fell back to the row-by-row index")

    monkeypatch.setattr(kernels, "_index_by_feature", unused)
    inputs = _same_keys(1, _FOUR)
    sum_components({alias: inputs[alias] for alias in _THREE})
    element_wise_max(inputs)
    element_wise_weighted_mean(inputs, weights=dict.fromkeys(_FOUR, 0.25))


# ---- access scores ----------------------------------------------------------


def _score_rows(
    distances: dict[Any, float | None], params: AccessScoreParams
) -> list[tuple[Any, Any]]:
    """The loop ``_score_kernel`` ran before it returned a batch."""
    out = []
    for feature_id, distance_m in distances.items():
        if params.scoring == "binary":
            score = binary_access_score(distance_m, threshold_m=params.threshold_m)
        else:
            score = soft_threshold_score(
                distance_m, threshold_m=params.threshold_m, slope=params.slope
            )
        out.append((feature_id, _exact(score)))
    return out


@pytest.mark.parametrize(
    "params",
    [
        AccessScoreParams(),
        AccessScoreParams(threshold_m=350),
        AccessScoreParams(scoring="soft_threshold"),
        AccessScoreParams(scoring="soft_threshold", threshold_m=800, slope=2.5),
    ],
    ids=["binary", "binary-350", "soft", "soft-800-2.5"],
)
def test_scores(params: AccessScoreParams) -> None:
    rng = random.Random(5)
    ids = _ids(rng, 5000)
    special = [
        None,
        math.nan,
        math.inf,
        -math.inf,
        -1.0,
        -0.0,
        0.0,
        350.0,
        500.0,
        800.0,
        1e9,
        70_500.0,
        500.0 * 141.0,
    ]
    distances: dict[Any, float | None] = {
        fid: (special[i] if i < len(special) else rng.uniform(0, 3000))
        for i, fid in enumerate(ids)
    }
    batch = _score_kernel(
        SimpleNamespace(methodology=resolve_methodology("legacy_v0")),
        {"distance_m": distances},
        params,
    )  # type: ignore[arg-type]
    assert _batch(batch) == _score_rows(distances, params)
