"""How the results of a re-run compare with those of the snapshot it is of.

A project draws its feature ids anew, so values are matched by place: the bounds of
their cell, point or area. Where several features share a place (two intersections
on one coordinate) their values are compared in order.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, get_args

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict

from ghsci.spatial.snapshots import (
    DEFAULT_SNAPSHOT_LAYERS,
    RESULTS_NAME,
    SAMPLE_POINT_RESULTS_NAME,
)
from ghsci.storage.interfaces.observation import QualityFlag

TOLERANCE = 1e-6
"""The largest difference that is arithmetic and not a result: of the value, or
absolute below 1. The legacy parity gate's."""
SAME_PLACE_DEG = 1e-7
"""Places closer than this (a centimetre) are one."""

Verdict = Literal["identical", "within_tolerance", "different", "missing"]


class IndicatorVerdict(BaseModel):
    """One indicator of a re-run beside the snapshot's."""

    model_config = ConfigDict(extra="forbid")

    slug: str
    network_mode: str | None
    verdict: Verdict
    values: int
    """How many values the snapshot has."""
    changed: int
    """How many are not exactly the same, those only one side has included."""
    max_difference: float | None
    """The largest difference between two values; ``None`` without such a pair."""


def compare_results(
    before: Mapping[str, Path], after: Mapping[str, Path]
) -> list[IndicatorVerdict]:
    """A verdict for each indicator of ``before``, by slug. Both are the result files
    of a run by name (``ghsci.spatial.snapshots``)."""
    old_places = _places(before)
    new_places = _match(old_places, _places(after))
    now = _Values(after, new_places)
    then = _Values(before, old_places)
    return [
        _verdict(slug, mode, saved, now.of(slug, mode))
        for slug, mode in sorted(then.indicators)
        if (saved := then.of(slug, mode)) is not None
    ]


def _verdict(
    slug: str, mode: str, old: pd.DataFrame, new: pd.DataFrame | None
) -> IndicatorVerdict:
    if new is None:
        new = old.iloc[:0]
        verdict: Verdict | None = "missing"
    else:
        verdict = None
    # both sorted by place, then value: rank n of a place meets rank n
    if np.array_equal(old["place"], new["place"]):
        a, b = old["value"].to_numpy(), new["value"].to_numpy()
        saved, current = old["flag"].to_numpy(), new["flag"].to_numpy()
        there = np.ones(len(a), dtype=bool)
    else:
        pairs = _ranked(old).merge(
            _ranked(new),
            on=["place", "rank"],
            how="outer",
            suffixes=("_old", "_new"),
            indicator="side",
        )
        a, b = pairs["value_old"].to_numpy(), pairs["value_new"].to_numpy()
        saved, current = pairs["flag_old"].to_numpy(), pairs["flag_new"].to_numpy()
        there = (pairs["side"] == "both").to_numpy()
    # Only compare the evidence the snapshot captured. A missing row still
    # differs from an explicit null, even when neither has a recorded flag.
    comparable = there & ((saved == -1) | (saved == current))
    empty = np.isnan(a) & np.isnan(b)
    # NaN where one side has no value, which is within no limit
    difference = np.where(empty, 0.0, np.abs(a - b))
    limit = TOLERANCE * np.fmax(1.0, np.fmax(np.abs(a), np.abs(b)))
    same = comparable & (empty | (a == b))
    if verdict is None:
        verdict = "different"
        if same.all():
            verdict = "identical"
        elif (comparable & (difference <= limit)).all():
            verdict = "within_tolerance"
    compared = difference[~np.isnan(a) & ~np.isnan(b)]
    return IndicatorVerdict(
        slug=slug,
        network_mode=mode or None,
        verdict=verdict,
        values=len(old),
        changed=int((~same).sum()),
        max_difference=float(compared.max()) if compared.size else None,
    )


def _ranked(values: pd.DataFrame) -> pd.DataFrame:
    return values.assign(rank=values.groupby("place", sort=False).cumcount())


def _places(files: Mapping[str, Path]) -> pd.DataFrame:
    """Where each feature is: its layer and its bounds, by id."""
    import geopandas as gpd

    layers = []
    for spec in DEFAULT_SNAPSHOT_LAYERS:
        path = files.get(f"{spec.type_slug}.parquet")
        if path is not None:
            layer = gpd.read_parquet(path, columns=["id", "geometry"])
            bounds = layer.geometry.bounds.assign(
                id=layer["id"].to_numpy(), layer=spec.type_slug
            )
            layers.append(bounds)
    places = pd.concat(layers, ignore_index=True)
    corners = ["layer", "minx", "miny", "maxx", "maxy"]
    places["place"] = places.groupby(corners, sort=False).ngroup()
    return pd.DataFrame(places)


def _match(old: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """``new`` with the ``place`` numbers of ``old``; one of its own (below zero)
    where nothing was there."""
    from scipy.spatial import cKDTree

    corners = ["minx", "miny", "maxx", "maxy"]
    place = -1 - new["place"].to_numpy()
    for layer, there in old.groupby("layer"):
        here = (new["layer"] == layer).to_numpy()
        distance, nearest = cKDTree(there[corners].to_numpy()).query(
            new.loc[here, corners].to_numpy(), distance_upper_bound=SAME_PLACE_DEG
        )
        found = np.isfinite(distance)
        matched = place[here]
        matched[found] = there["place"].to_numpy()[nearest[found]]
        place[here] = matched
    return pd.DataFrame(new.assign(place=place))


class _Values:
    """Index the long results once and read wide sample-point columns on demand."""

    def __init__(self, files: Mapping[str, Path], places: pd.DataFrame) -> None:
        import pyarrow.parquet as pq

        self._places = places.set_index("id")["place"]
        keys = ["feature_id", "indicator_slug", "network_mode"]
        with pq.ParquetFile(files[RESULTS_NAME], read_dictionary=keys) as source:
            rows = source.read(
                columns=[*keys, "value_numeric", "quality_flag"]
            ).to_pandas(categories=["quality_flag"])
        # Fixed category order makes the compact codes comparable across files.
        if "quality_flag" in rows:
            flags = pd.Categorical(rows.pop("quality_flag")).set_categories(
                get_args(QualityFlag)
            )
            if flags.isna().any():
                raise ValueError("Invalid quality flag in snapshot results")
            rows["flag"] = flags.codes
        else:
            rows["flag"] = np.int8(-1)
        rows["place"] = self._place_of(rows.pop("feature_id"))
        rows["network_mode"] = rows["network_mode"].astype(object).fillna("")
        self._rows = rows.rename(columns={"value_numeric": "value"})
        self._groups = self._rows.groupby(
            ["indicator_slug", "network_mode"], observed=True
        ).indices
        self._points: Any = None
        columns: list[str] = []
        if (path := files.get(SAMPLE_POINT_RESULTS_NAME)) is not None:
            self._points = pq.ParquetFile(path)
            columns = [
                name
                for name in self._points.schema_arrow.names
                if name not in ("feature_id", "grid_id")
            ]
            ids = self._points.read(columns=["feature_id"]).to_pandas()["feature_id"]
            self._point_places = self._place_of(ids)
        self.indicators = {*self._groups, *((name, "") for name in columns)}

    def _place_of(self, ids: pd.Series) -> np.ndarray:
        return np.asarray(ids.astype(object).map(self._places), dtype=np.float64)

    def of(self, slug: str, mode: str) -> pd.DataFrame | None:
        """The indicator's values, by place and size; ``None`` when it has none."""
        if (slug, mode) not in self.indicators:
            return None
        if (slug, mode) in self._groups:
            rows = self._rows.iloc[self._groups[slug, mode]]
            flag = rows["flag"].to_numpy()
            place, value = rows["place"].to_numpy(), rows["value"].to_numpy(np.float64)
        else:
            column = self._points.read(columns=[slug]).column(0)
            place = self._point_places
            value = column.to_pandas().to_numpy(dtype=np.float64, na_value=np.nan)
            # Wide sample-point columns only store nullable values.
            flag = np.full(len(value), -1, dtype=np.int8)
        order = np.lexsort((flag, value, place))
        return pd.DataFrame(
            {"place": place[order], "value": value[order], "flag": flag[order]}
        )


__all__ = ["TOLERANCE", "IndicatorVerdict", "compare_results"]
