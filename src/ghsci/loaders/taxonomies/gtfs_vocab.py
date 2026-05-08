"""GTFS Layer 1 vocabularies (M9).

Per the M9 industry-research validation: the GtfsLoader adopts
EXTERNAL standards as Pydantic Literal types rather than inventing
GHSCI-specific names, so curated rows are cross-walkable to other
transit-analysis tooling.

* ``TCQSMTimeWindow`` — Transit Capacity & QoS Manual 3rd ed.
  (TCRP Report 165, TRB 2013) time-of-day buckets. Industry-standard
  in North American transit-planning practice; the closest
  authoritative time-window taxonomy. Reference:
  https://www.trb.org/Main/Blurbs/169437.aspx

* ``NACTOFrequencyClass`` — NACTO Transit Street Design Guide
  ("Service Frequency" chapter) thresholds for "very frequent",
  "frequent", and looser cutoffs. v2 default is ``frequent_20``
  (WHO Healthy Cities lean); the legacy GHSCI v0 paper (Boeing &
  Higgs, *Lancet Planet Health* 2022) used ``frequent_30`` — operators
  wanting bit-exact v0 parity set that. Reference:
  https://nacto.org/publication/transit-street-design-guide/

* ``RouteType`` — GTFS spec route_type enum values. Standard codes
  (0=Tram, 1=Subway, 2=Rail, 3=Bus, 4=Ferry, 5=Cable Tram,
  6=Aerial Lift, 7=Funicular, 11=Trolleybus, 12=Monorail). Reference:
  https://gtfs.org/schedule/reference/#routestxt
"""

from __future__ import annotations

from typing import Literal

# ---------------------------------------------------------------------
# TCQSM time-window enum (TCRP Report 165, TRB 2013).
# ---------------------------------------------------------------------

TCQSMTimeWindow = Literal[
    "weekday_am_peak",  # 07:00–10:00 (TCQSM-acceptable AM-peak window)
    "weekday_midday",  # 10:00–15:00
    "weekday_pm_peak",  # 15:00–18:00
    "weekday_evening",  # 18:00–22:00
    "weekday_night",  # 22:00–06:00
    "saturday_daytime",  # 09:00–18:00
    "sunday_daytime",  # 09:00–18:00
]
"""TCQSM time-of-day buckets, used by ``GtfsLoaderParams.time_window``.
The default (``weekday_am_peak``) matches both TCQSM and the legacy
GHSCI v0 paper's chosen window."""


def time_window_to_hhmm(window: TCQSMTimeWindow) -> tuple[str, str]:
    """Resolve a TCQSM enum value to ``(start_hhmm, end_hhmm)`` strings
    for gtfs-kit's ``compute_stop_stats``. The mappings are pinned —
    the TCQSM document specifies these ranges and we don't deviate."""
    return _TCQSM_HOURS[window]


_TCQSM_HOURS: dict[TCQSMTimeWindow, tuple[str, str]] = {
    "weekday_am_peak": ("07:00:00", "10:00:00"),
    "weekday_midday": ("10:00:00", "15:00:00"),
    "weekday_pm_peak": ("15:00:00", "18:00:00"),
    "weekday_evening": ("18:00:00", "22:00:00"),
    # Night is the cross-midnight bucket — gtfs-kit's
    # compute_stop_stats handles times >24h natively (a GTFS spec
    # convention for trips spanning midnight); we encode the late-
    # night portion as 22-30 (i.e. 22:00 to 06:00 next day).
    "weekday_night": ("22:00:00", "30:00:00"),
    "saturday_daytime": ("09:00:00", "18:00:00"),
    "sunday_daytime": ("09:00:00", "18:00:00"),
}


def time_window_is_weekend(window: TCQSMTimeWindow) -> bool:
    """``True`` if the window covers a weekend day; loader picks the
    representative_date accordingly."""
    return window in ("saturday_daytime", "sunday_daytime")


# ---------------------------------------------------------------------
# NACTO frequency-class thresholds.
# ---------------------------------------------------------------------

NACTOFrequencyClass = Literal[
    "frequent_10",  # ≤ 10 min — NACTO "very frequent"
    "frequent_15",  # ≤ 15 min — NACTO "frequent"
    "frequent_20",  # ≤ 20 min — WHO Healthy Cities lean (v2 default)
    "frequent_30",  # ≤ 30 min — legacy GHSCI v0 parity
]
"""Named headway thresholds. Stops with ``headway_min`` ≤ the
corresponding minutes pass the indicator's frequency gate. Naming
preserves cross-study comparability with NACTO + Boeing & Higgs."""


def threshold_class_to_minutes(cls: NACTOFrequencyClass) -> int:
    """Resolve a NACTO enum value to the integer minute threshold."""
    return _NACTO_MINUTES[cls]


_NACTO_MINUTES: dict[NACTOFrequencyClass, int] = {
    "frequent_10": 10,
    "frequent_15": 15,
    "frequent_20": 20,
    "frequent_30": 30,
}


# ---------------------------------------------------------------------
# GTFS-spec route_type enum.
# ---------------------------------------------------------------------

RouteType = Literal[
    0,  # Tram, Streetcar, Light rail
    1,  # Subway, Metro
    2,  # Rail (intercity, commuter)
    3,  # Bus
    4,  # Ferry
    5,  # Cable Tram
    6,  # Aerial Lift, Suspended cable car
    7,  # Funicular
    11,  # Trolleybus
    12,  # Monorail
]
"""GTFS spec ``route_type`` values used by GhsCI. Excluded:
extended GTFS route_types (100-1700 range) are agency-specific
classifications outside the WHO indicator's intended scope; if a
real city ships a feed using only extended types we'll add support
under v1.x."""


__all__ = [
    "NACTOFrequencyClass",
    "RouteType",
    "TCQSMTimeWindow",
    "threshold_class_to_minutes",
    "time_window_is_weekend",
    "time_window_to_hhmm",
]
