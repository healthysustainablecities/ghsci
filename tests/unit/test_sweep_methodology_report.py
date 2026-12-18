"""The v0 → v1 report: what moved, by how much, and blamed on what."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.sweep.methodology_report import render

pytestmark = pytest.mark.unit


def _arm(path: Path, indicators: list[dict]) -> Path:
    path.write_text(
        json.dumps(
            {
                "case_key": "monaco/baseline",
                "region_key": "monaco",
                "variant": "baseline",
                "project_id": "p",
                "started_at": "2026-09-03T00:00:00+00:00",
                "indicators": indicators,
            }
        )
        + "\n"
    )
    return path


def _ind(slug: str, grain: str, value: float, sha: str) -> dict:
    return {
        "slug": slug,
        "result_grain": grain,
        "computed": True,
        "count": 1,
        "non_null": 1,
        "min_value": value,
        "max_value": value,
        "values_sha256": sha,
    }


def test_a_region_indicator_reports_its_exact_percentage_change(tmp_path: Path) -> None:
    """Region grain carries one value per city, so min == max == the published
    figure and the delta is exact rather than bounded.

    Uses a ratio-scale indicator deliberately: a percentage is only meaningful
    where zero means zero. This test used to assert a percentage on
    ``pop_walkability``, which is a z-score sum — encoding the very mistake
    ``has_meaningful_zero`` now prevents."""
    v0 = _arm(
        tmp_path / "v0.jsonl",
        [_ind("pop_pct_access_500m_convenience_score", "region", 40.0, "a" * 8)],
    )
    v1 = _arm(
        tmp_path / "v1.jsonl",
        [_ind("pop_pct_access_500m_convenience_score", "region", 30.0, "b" * 8)],
    )

    report = render(v0, v1)

    assert "-25.00%" in report
    assert "1 published (case, indicator) pairs moved" in report


def test_an_unchanged_digest_is_reported_as_bit_identical(tmp_path: Path) -> None:
    """Equal digests mean the surface did not move at all — the claim a flip
    needs, and one that min/max alone cannot make."""
    same = _ind("region_area_sqkm", "region", 79.8, "c" * 8)
    v0 = _arm(tmp_path / "v0.jsonl", [same])
    v1 = _arm(tmp_path / "v1.jsonl", [dict(same)])

    report = render(v0, v1)

    assert "0 published (case, indicator) pairs moved; 1 are bit-identical" in report
    assert "region_area_sqkm" in report


def test_compute_intermediates_are_not_reported_as_published_movement(
    tmp_path: Path,
) -> None:
    """Sample grain is not a portal object and no longer even persists rows;
    counting it as a published change would inflate the flip's blast radius."""
    v0 = _arm(
        tmp_path / "v0.jsonl", [_ind("sp_walkability_index", "sample_point", 1.0, "d")]
    )
    v1 = _arm(
        tmp_path / "v1.jsonl", [_ind("sp_walkability_index", "sample_point", 2.0, "e")]
    )

    report = render(v0, v1)

    assert "0 published (case, indicator) pairs moved" in report


def test_the_largest_mover_leads_and_names_its_cause(tmp_path: Path) -> None:
    """A flip is a decision about the biggest moves, so they are ranked ahead
    of the per-city tables and each carries the change that produced it."""
    v0 = _arm(
        tmp_path / "v0.jsonl",
        [
            _ind(
                "pop_pct_access_500m_public_open_space_large_score", "region", 48.0, "f"
            ),
            _ind("pop_pct_access_500m_convenience_score", "region", 89.0, "h"),
        ],
    )
    v1 = _arm(
        tmp_path / "v1.jsonl",
        [
            _ind(
                "pop_pct_access_500m_public_open_space_large_score", "region", 24.0, "g"
            ),
            _ind("pop_pct_access_500m_convenience_score", "region", 88.1, "i"),
        ],
    )

    report = render(v0, v1)
    ratio = report.split("### Ratio-scale indicators")[1].split("###")[0]
    open_space = ratio.index("public_open_space_large")
    convenience = ratio.index("convenience")

    assert open_space < convenience, "the 50% move must rank above the 1% one"
    assert "PR9 entrance-first" in ratio


def test_an_unknown_indicator_is_admitted_rather_than_guessed(tmp_path: Path) -> None:
    """The attribution table used to end with a catch-all, so an indicator
    nobody had considered came out confidently blamed on the connector and
    network-shape changes — and ``region_area_sqkm`` moving has nothing to do
    with connectors. A wrong cause stated plainly is worse than an admission,
    because the reader stops looking."""
    v0 = _arm(tmp_path / "v0.jsonl", [_ind("region_area_sqkm", "region", 79.8, "j")])
    v1 = _arm(tmp_path / "v1.jsonl", [_ind("region_area_sqkm", "region", 80.9, "k")])

    report = render(v0, v1)

    assert "UNATTRIBUTED" in report
    assert "symmetric connectors" not in report


def test_the_caption_says_what_the_two_arms_actually_are(tmp_path: Path) -> None:
    """The same generator serves the resolution question, where BOTH arms are
    v1 and only the cell size differs. Labelling by position printed
    "legacy_v0 vs v1" over a comparison that was nothing of the sort — a
    caption that quietly misattributes the whole table."""
    v0 = _arm(tmp_path / "a.jsonl", [_ind("pop_walkability", "region", 1.0, "m")])
    v1 = _arm(tmp_path / "b.jsonl", [_ind("pop_walkability", "region", 2.0, "n")])
    for path, grid in ((v0, 100.0), (v1, 250.0)):
        record = json.loads(path.read_text())
        record["methodology"] = "legacy_v4_16"
        record["grid_size_m"] = grid
        path.write_text(json.dumps(record) + "\n")

    caption = render(v0, v1).splitlines()[1]

    assert "100.0 m cells" in caption
    assert "250.0 m cells" in caption
    assert "legacy_v0" not in caption


def test_a_case_record_accepts_every_field_the_driver_writes() -> None:
    """The driver's own construction, validated.

    ``CaseRecord`` is ``extra="forbid"``, so a field the driver passes but the
    model does not declare raises at construction — and it raises again in the
    handler that tries to record the failure, taking the whole sweep down on
    case 1. That shipped: ``--grid-size-m`` was threaded through the driver
    while the model never gained the field.

    The report tests did not catch it because they build records as raw JSON
    dicts, which is the right shape for testing the READER and no test at all
    of the writer. This constructs the model the way the driver does.
    """
    from tests.sweep.models import CaseRecord

    record = CaseRecord(
        case_key="monaco/baseline",
        region_key="monaco",
        variant="baseline",
        methodology="legacy_v4_16",
        grid_size_m=250.0,
        project_id="p",
        started_at="2026-09-03T00:00:00+00:00",
    )

    assert record.methodology == "legacy_v4_16"
    assert record.grid_size_m == 250.0
    # Round-trips as JSONL, which is how an arm is actually stored.
    assert CaseRecord.model_validate_json(record.model_dump_json()) == record


def test_an_index_score_is_not_ranked_by_percentage(tmp_path: Path) -> None:
    """A percentage needs a real zero. ``pop_walkability`` is a sum of
    z-scores — centred near zero by construction, freely negative — so a
    percentage on it measures proximity to the origin, not size of change.

    This is the case that exposed it. Valletta moved -0.063 to -0.038: an
    absolute shift of 0.026 index units, about a sixtieth of the index's
    spread. As a percentage that is +40 %, which topped the largest-movers
    table above real changes twenty times its size, and drove a wrong claim
    about how much v1 moves walkability.
    """
    v0 = _arm(
        tmp_path / "v0.jsonl",
        [
            _ind("pop_walkability", "region", -0.063, "p"),
            _ind("pop_pct_access_500m_convenience_score", "region", 89.2, "r"),
        ],
    )
    v1 = _arm(
        tmp_path / "v1.jsonl",
        [
            _ind("pop_walkability", "region", -0.038, "q"),
            _ind("pop_pct_access_500m_convenience_score", "region", 88.8, "s"),
        ],
    )

    report = render(v0, v1)

    # The index reports an absolute shift, never a percentage.
    assert "+0.025" in report or "+0.026" in report
    walkability_line = next(
        line
        for line in report.splitlines()
        if "pop_walkability" in line and "|" in line
    )
    assert "%" not in walkability_line
    # And it is ranked in its own table, not against the ratio-scale ones.
    assert "Index scores — absolute change" in report
    assert "Ratio-scale indicators — percentage change" in report


def test_an_unknown_slug_falls_back_but_a_broken_registry_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A slug the registry does not know falls back to a percentage, matching
    the old behaviour. A registry that cannot be READ must not.

    The catch here was a bare ``Exception``, so an import failure or an empty
    registry would have returned True for every slug — silently reinstating
    percentages on the index scores this function exists to protect, with no
    signal that anything was wrong.
    """
    from tests.sweep import methodology_report as mod

    assert mod.has_meaningful_zero("not_a_real_slug") is True

    class _Broken:
        def get(self, slug: str):
            raise RuntimeError("registry unavailable")

    monkeypatch.setattr(
        "ghsci.indicators.registry.indicator_registry", _Broken(), raising=True
    )
    with pytest.raises(RuntimeError, match="registry unavailable"):
        mod.has_meaningful_zero("pop_walkability")
