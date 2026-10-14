"""Tier 1 — the settings page's list of catalogue feeds for a study area.

The fixture holds 13 real Mobility Database rows (2026-10-13). The review of
that date measured the old discovery on these cities: it never offered the NL
feed for Amsterdam, De Lijn for Ghent or PTV for Melbourne, because it filtered
on the catalogue's country and box size (often wrong) and dropped expired
feeds. Here nothing is filtered on that metadata; it only ranks.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ghsci.loaders.builtins._gtfs_fetch import Candidate, _catalogue, rank_candidates

pytestmark = pytest.mark.unit

ROWS = _catalogue(
    (Path(__file__).parents[1] / "fixtures/gtfs_catalogue_sample.csv").read_text()
)
MILAN = (9.041, 45.387, 9.278, 45.536)
AMSTERDAM = (4.73, 52.28, 5.07, 52.43)
GHENT = (3.63, 51.0, 3.81, 51.11)
MELBOURNE = (144.59, -38.10, 145.25, -37.60)
LAS_PALMAS = (-15.497, 28.029, -15.403, 28.171)


def _ids(candidates: list[Candidate]) -> list[str]:
    return [c.feed_id for c in candidates]


def test_the_city_operator_ranks_first_and_expired_feeds_come_last() -> None:
    feeds, wide = rank_candidates(ROWS, MILAN, "IT")
    assert feeds[0].feed_id == "mdb-2666"  # ATM
    assert feeds[0].status == "current" and feeds[0].official
    stav = next(c for c in feeds if c.feed_id == "tld-2236")
    assert stav.status == "expired"
    assert [c.status for c in feeds] == sorted(
        (c.status for c in feeds), key=lambda s: s != "current"
    )
    assert {"mdb-3427", "tdg-83582"} <= set(_ids(wide))  # Livno, SNCF


def test_a_national_feed_with_a_broken_box_is_listed_not_rejected() -> None:
    # The NL feed's box reaches (0, 0) through a stray stop, and the catalogue
    # places it in Austria. It is the Amsterdam operator: it must be listed.
    feeds, wide = rank_candidates(ROWS, AMSTERDAM, "NL")
    assert "mdb-1077" in _ids(feeds) + _ids(wide)


def test_an_expired_feed_is_listed_and_its_replaced_copy_is_not() -> None:
    feeds, _ = rank_candidates(ROWS, GHENT, "BE")
    de_lijn = next(c for c in feeds if c.feed_id == "mdb-684")
    assert de_lijn.status == "expired"
    assert "mdb-1869" not in _ids(feeds)  # deprecated, redirects to mdb-684


def test_a_feed_without_a_box_is_listed_by_country() -> None:
    feeds, _ = rank_candidates(ROWS, MELBOURNE, "AU")
    ptv = next(c for c in feeds if c.feed_id == "mdb-3340")
    assert ptv.bbox is None and ptv.score == 0
    assert "mdb-3340" not in _ids(rank_candidates(ROWS, MELBOURNE, None)[0])


def test_two_copies_of_one_network_are_both_listed() -> None:
    feeds, _ = rank_candidates(ROWS, LAS_PALMAS, "ES")
    copies = [c for c in feeds if c.feed_id in {"tld-767", "mdb-2783"}]
    assert len(copies) == 2 and copies[0].score == copies[1].score


def test_search_reaches_beyond_the_area_and_ignores_case_and_accents() -> None:
    feeds, wide = rank_candidates(ROWS, LAS_PALMAS, "ES", q="MILANESI")
    assert _ids(feeds + wide) == ["mdb-2666"]
    feeds, wide = rank_candidates(ROWS, LAS_PALMAS, "ES", q="Baleària")
    assert _ids(feeds + wide) == []


def test_a_feed_that_needs_a_login_and_has_no_hosted_copy_is_not_downloadable() -> None:
    row = dict(next(r for r in ROWS if r["id"] == "mdb-855"))
    row.update({"urls.latest": "", "urls.authentication_type": "2"})
    (only,), _ = rank_candidates((row,), MILAN, "IT")
    assert only.downloadable is False
    feeds, _ = rank_candidates(ROWS, MILAN, "IT")
    assert all(c.downloadable for c in feeds)


@pytest.mark.parametrize(
    "link", ["http://www.example.it/gtfs.zip", "https://www.example.it:8080/gtfs.zip"]
)
def test_a_feed_whose_only_link_is_not_plain_https_is_not_downloadable(
    link: str,
) -> None:
    """Only plain https is ever fetched, so such a feed could never be added."""
    row = dict(next(r for r in ROWS if r["id"] == "mdb-855"))
    row.update({"urls.latest": "", "urls.direct_download": link})
    (only,), _ = rank_candidates((row,), MILAN, "IT")
    assert only.downloadable is False
    row["urls.direct_download"] = "https://www.example.it/gtfs.zip"
    (only,), _ = rank_candidates((row,), MILAN, "IT")
    assert only.downloadable is True
