"""The methodology-baseline comparator: match, drift, one-sided, degraded."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.sweep.baseline_diff import main

pytestmark = pytest.mark.unit


def _write(path: Path, cases: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(c) for c in cases) + "\n")
    return path


def _case(slug_shas: dict[str, str | None], case_key: str = "monaco/baseline") -> dict:
    return {
        "case_key": case_key,
        "indicators": [
            {
                "slug": slug,
                "values_sha256": sha,
                "count": 3,
                "non_null": 3,
                "min_value": 0.0,
                "max_value": 1.0,
            }
            for slug, sha in slug_shas.items()
        ],
    }


def test_identical_runs_match(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    a = _write(tmp_path / "a.jsonl", [_case({"walkability": "aa" * 32})])
    b = _write(tmp_path / "b.jsonl", [_case({"walkability": "aa" * 32})])
    assert main([str(a), str(b)]) == 0
    assert "identical" in capsys.readouterr().out


def test_value_drift_fails_via_digest(tmp_path: Path) -> None:
    a = _write(tmp_path / "a.jsonl", [_case({"walkability": "aa" * 32})])
    b = _write(tmp_path / "b.jsonl", [_case({"walkability": "bb" * 32})])
    assert main([str(a), str(b)]) == 1


def test_one_sided_slug_fails(tmp_path: Path) -> None:
    a = _write(
        tmp_path / "a.jsonl", [_case({"walkability": "aa" * 32, "extra": "cc" * 32})]
    )
    b = _write(tmp_path / "b.jsonl", [_case({"walkability": "aa" * 32})])
    assert main([str(a), str(b)]) == 1


def test_missing_digest_degrades_to_summary_fields(tmp_path: Path) -> None:
    old = _case({"walkability": None})
    new = _case({"walkability": None})
    new["indicators"][0]["max_value"] = 2.0
    a = _write(tmp_path / "a.jsonl", [new])
    b = _write(tmp_path / "b.jsonl", [old])
    assert main([str(a), str(b)]) == 1


def test_all_digests_differing_warns_about_mismatched_data_dirs(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """Every comparable slug differing is not what a methodology change looks
    like — it is what comparing two data directories looks like, because the
    digest covers per-database feature ids. The wall of differences reads as a
    catastrophe, so the comparator has to name the likely cause itself."""
    slugs = [f"slug_{i}" for i in range(6)]
    a = _write(
        tmp_path / "a.jsonl", [_case({s: f"{i:02x}" * 32 for i, s in enumerate(slugs)})]
    )
    b = _write(
        tmp_path / "b.jsonl",
        [_case({s: f"{i + 100:02x}" * 32 for i, s in enumerate(slugs)})],
    )

    assert main([str(a), str(b)]) == 1
    assert "different GHSCI_SWEEP_DIRs" in capsys.readouterr().out


def test_a_partial_difference_is_not_reported_as_a_data_dir_mistake(
    tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """A real methodology change moves some slugs and leaves others alone. The
    hint must stay quiet there, or it trains the reader to ignore it."""
    slugs = [f"slug_{i}" for i in range(6)]
    a = _write(
        tmp_path / "a.jsonl", [_case({s: f"{i:02x}" * 32 for i, s in enumerate(slugs)})]
    )
    changed = {s: f"{i:02x}" * 32 for i, s in enumerate(slugs)}
    changed["slug_0"] = "ff" * 32
    b = _write(tmp_path / "b.jsonl", [_case(changed)])

    assert main([str(a), str(b)]) == 1
    assert "different GHSCI_SWEEP_DIRs" not in capsys.readouterr().out
