"""Tier 1 — the settings page's list of catalogue feeds for a study area.

The fixture holds 13 real Mobility Database rows (2026-10-13). The review of
that date measured the old discovery on these cities: it never offered the NL
feed for Amsterdam, De Lijn for Ghent or PTV for Melbourne, because it filtered
on the catalogue's country and box size (often wrong) and dropped expired
feeds. Here the box only decides which feeds are checked (the page lists a feed once
its check finds stops in the area), and a feed with no box is found by search.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import shapely

from ghsci.loaders.builtins._gtfs_fetch import Candidate, _catalogue, rank_candidates

pytestmark = pytest.mark.unit

ROWS = _catalogue(
    (Path(__file__).parents[1] / "fixtures/gtfs_catalogue_sample.csv").read_text()
)
MILAN = shapely.box(9.041, 45.387, 9.278, 45.536)
AMSTERDAM = shapely.box(4.73, 52.28, 5.07, 52.43)
GHENT = shapely.box(3.63, 51.0, 3.81, 51.11)
MELBOURNE = shapely.box(144.59, -38.10, 145.25, -37.60)
LAS_PALMAS = shapely.box(-15.497, 28.029, -15.403, 28.171)


def _ids(candidates: list[Candidate]) -> list[str]:
    return [c.feed_id for c in candidates]


def test_the_city_operator_ranks_first_and_expired_feeds_come_last() -> None:
    feeds, wide = rank_candidates(ROWS, MILAN)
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
    feeds, wide = rank_candidates(ROWS, AMSTERDAM)
    assert "mdb-1077" in _ids(feeds) + _ids(wide)


def test_an_expired_feed_is_listed_and_its_replaced_copy_is_not() -> None:
    feeds, _ = rank_candidates(ROWS, GHENT)
    de_lijn = next(c for c in feeds if c.feed_id == "mdb-684")
    assert de_lijn.status == "expired"
    assert "mdb-1869" not in _ids(feeds)  # deprecated, redirects to mdb-684


def test_ptv_without_a_box_is_found_by_searching_its_name_or_state() -> None:
    feeds, wide = rank_candidates(ROWS, MELBOURNE)
    assert "mdb-3340" not in _ids(feeds + wide)
    for q in ("PTV", "victoria"):
        feeds, _ = rank_candidates(ROWS, MELBOURNE, q=q)
        ptv = next(c for c in feeds if c.feed_id == "mdb-3340")
        assert ptv.bbox is None and ptv.score == 0


def test_two_copies_of_one_network_are_both_listed() -> None:
    feeds, _ = rank_candidates(ROWS, LAS_PALMAS)
    copies = [c for c in feeds if c.feed_id in {"tld-767", "mdb-2783"}]
    assert len(copies) == 2 and copies[0].score == copies[1].score


def test_search_reaches_beyond_the_area_and_ignores_case_and_accents() -> None:
    feeds, wide = rank_candidates(ROWS, LAS_PALMAS, q="MILANESI")
    assert _ids(feeds + wide) == ["mdb-2666"]
    feeds, wide = rank_candidates(ROWS, LAS_PALMAS, q="Baleària")
    assert _ids(feeds + wide) == []


def test_a_feed_that_needs_a_login_and_has_no_hosted_copy_is_not_downloadable() -> None:
    row = dict(next(r for r in ROWS if r["id"] == "mdb-855"))
    row.update({"urls.latest": "", "urls.authentication_type": "2"})
    (only,), _ = rank_candidates((row,), MILAN)
    assert only.downloadable is False
    feeds, _ = rank_candidates(ROWS, MILAN)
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
    (only,), _ = rank_candidates((row,), MILAN)
    assert only.downloadable is False
    row["urls.direct_download"] = "https://www.example.it/gtfs.zip"
    (only,), _ = rank_candidates((row,), MILAN)
    assert only.downloadable is True


# --- Only feeds that can serve the study area are checked and listed ----------

# Turin's study area is a polygon; a feed whose box only grazes its bounding box
# (the review found Aix-Marseille and Région PACA listed for Turin) is no
# candidate. The polygon here is an L: its box's north-east corner is empty.
TURIN = shapely.Polygon(
    [
        (7.58, 45.00),
        (7.77, 45.00),
        (7.77, 45.06),
        (7.66, 45.06),
        (7.66, 45.14),
        (7.58, 45.14),
    ]
)


def _row(
    feed_id: str, box: tuple[str, str, str, str] | None, country: str = "IT"
) -> dict[str, str]:
    """A current, downloadable catalogue row with ``box`` as (W, S, E, N)."""
    row = dict(next(r for r in ROWS if r["id"] == "mdb-855"))
    w, s, e, n = box or ("", "", "", "")
    row.update(
        {
            "id": feed_id,
            "provider": feed_id,
            "location.country_code": country,
            "location.bounding_box.minimum_longitude": w,
            "location.bounding_box.minimum_latitude": s,
            "location.bounding_box.maximum_longitude": e,
            "location.bounding_box.maximum_latitude": n,
        }
    )
    return row


def test_a_box_that_crosses_only_the_areas_bounding_box_is_no_candidate() -> None:
    grazing = _row("grazing", ("7.70", "45.08", "7.80", "45.20"))
    inside = _row("inside", ("7.60", "45.02", "7.70", "45.10"))
    feeds, wide = rank_candidates((grazing, inside), TURIN)
    assert _ids(feeds + wide) == ["inside"]


def test_a_feed_without_a_box_is_found_only_by_search() -> None:
    marsala = _row("Comune di Marsala", None)
    feeds, wide = rank_candidates((marsala,), TURIN)
    assert feeds + wide == []
    feeds, _ = rank_candidates((marsala,), TURIN, q="marsala")
    assert _ids(feeds) == ["Comune di Marsala"]


# A region-sized study area (Piedmont): a box stretched to (0, 0) is not 1000x
# larger than it, so only its being broken sends it to the on-demand group.
PIEDMONT = shapely.box(6.6, 44.0, 9.2, 46.5)
STRAY_STOP = ("0", "0", "10.19", "50.11")  # MD validator: point_near_origin
IMPOSSIBLE = ("7.60", "45.00", "7.70", "95.00")  # a latitude past the pole


@pytest.mark.parametrize("box", [STRAY_STOP, IMPOSSIBLE])
def test_a_broken_box_is_only_ever_checked_on_demand(
    box: tuple[str, str, str, str],
) -> None:
    """It may still be the area's network (the NL feed for Amsterdam), so it waits
    with the national feeds, which are checked when opened and listed only with
    stops in the area."""
    feeds, wide = rank_candidates((_row("broken", box),), PIEDMONT)
    assert feeds == [] and _ids(wide) == ["broken"]
