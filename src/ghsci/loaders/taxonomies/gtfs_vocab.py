"""GTFS Layer 1 vocabularies (M9).

Per the M9 industry-research validation: the GtfsLoader adopts EXTERNAL
standards as Pydantic Literal types rather than inventing GHSCI-specific
names, so curated rows are cross-walkable to other transit-analysis tooling.

**The rule this module enforces: the vocabulary holds STANDARDS. A project's
own values live in that project's config, stated explicitly.** A named bucket
is shorthand *for* a concrete band, never the only band available — hence
``TimeWindow = TCQSMTimeWindow | TimeOfDayWindow``. (An earlier revision added
a ``ghsci_daytime`` member so the Las Palmas example could pin legacy's
07:00-19:00 ``analysis_period``. That is one project's number, not a standard;
the example now states the band explicitly, which is also better documentation
than an opaque name a reader has to look up.)

* ``TCQSMTimeWindow`` — Transit Capacity & QoS Manual 3rd ed. (TCRP Report 165,
  TRB 2013) time-of-day buckets. Industry-standard in North American
  transit-planning practice; the closest authoritative time-window taxonomy.
  Reference: https://www.trb.org/Main/Blurbs/169437.aspx

* ``TimeOfDayWindow`` — an explicit ``(start, end)`` band for everything TCQSM
  does not name.

* ``RouteType`` — GTFS spec route_type enum values. Standard codes
  (0=Tram, 1=Subway, 2=Rail, 3=Bus, 4=Ferry, 5=Cable Tram,
  6=Aerial Lift, 7=Funicular, 11=Trolleybus, 12=Monorail). Reference:
  https://gtfs.org/schedule/reference/#routestxt

* ``DayOfWeek`` — the GTFS ``calendar.txt`` weekday column names.
"""

from __future__ import annotations

import re
from typing import Any, Literal

import pandas as pd
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

# ---------------------------------------------------------------------
# Day-of-week vocabulary (GTFS calendar.txt column names).
# ---------------------------------------------------------------------

DayOfWeek = Literal[
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
]

#: All seven, ordered to index directly by ``datetime.date.weekday()``
#: (Monday=0 … Sunday=6). ``_gtfs_calendar.weekday_column`` indexes this.
#: Lowercase because those are the literal ``calendar.txt`` column names.
DAYS_OF_WEEK: tuple[DayOfWeek, ...] = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)

#: Mon–Fri. The default service days for a window that does not name its own —
#: the standard service-frequency convention, and legacy v0's
#: ``get_hlc_stop_frequency(dow=['monday'…'friday'])``.
WEEKDAYS: tuple[DayOfWeek, ...] = DAYS_OF_WEEK[:5]


# ---------------------------------------------------------------------
# Time-of-day window: a TCQSM bucket, or an explicit band.
# ---------------------------------------------------------------------

TCQSMTimeWindow = Literal[
    "weekday_am_peak",  # 07:00–10:00
    "weekday_midday",  # 10:00–15:00
    "weekday_pm_peak",  # 15:00–18:00
    "weekday_evening",  # 18:00–22:00
    "weekday_night",  # 22:00–06:00, encoded 22–30 (see below)
    "saturday_daytime",  # 09:00–18:00
    "sunday_daytime",  # 09:00–18:00
]
"""TCQSM time-of-day buckets (TCRP Report 165). Each is **day-scoped by
construction** — the day is part of the standard's definition, not decoration,
so ``time_window_to_days`` reads it back out (``saturday_daytime`` → Saturday).
Anything TCQSM does not name is a ``TimeOfDayWindow``."""


_GTFS_TIME = re.compile(r"(\d+)(:[0-5]\d:[0-5]\d)", re.ASCII)


class TimeOfDayWindow(BaseModel):
    """An explicit ``HH:MM:SS`` measurement band — for every window TCQSM does
    not name (e.g. a 06:30–20:00 service day).

    Two rules, both enforced by the validator, both there because breaking either
    yields **null headways and 0% frequent-service access with no error**:

    1. ``HH:MM:SS`` only — the grammar gtfs-kit's ``compute_stop_stats`` actually reads.
       ``end`` may exceed 24 h (GTFS encodes a post-midnight departure on the previous
       service day as ``25:30:00``), but nothing looser parses.
    2. **A window crossing midnight uses that >24h notation** (``22:00:00`` →
       ``30:00:00``, as ``weekday_night`` does), **never a wrap-around**
       (``22:00:00`` → ``06:00:00``).

    NOTE for future edits: do NOT validate these with ``pd.to_timedelta``. The rest of
    the GTFS path parses *feed* times with pandas, and it is tempting to reuse it here —
    but pandas' grammar is strictly wider than the engine's, and that gap is a silent
    data-loss bug (it accepts ``"7h"``, ``"0"``, ``"07:00:00.5"``). The bounds must be
    parsed by whatever computes the headway."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    start: str
    end: str

    @field_validator("start", "end", mode="before")
    @classmethod
    def _gtfs_time(cls, raw: Any) -> Any:
        """GTFS ``Time``: HH:MM:SS, H:MM:SS also accepted, hours past 24 allowed.
        The hours are stored with two digits at least and no leading zero beyond
        them (``7:00:00`` → ``07:00:00``, ``010:00:00`` → ``10:00:00``; ``25:30:00``
        stays): the legacy counter compares times as text, where "7:00:00" sorts
        after every "07:xx" departure and "010:00:00" before them, so every reader
        gets one form. Nothing else passes: gtfs-kit's int() parser would also take
        a sign, spaces, full-width digits or a minute of 75."""
        found = _GTFS_TIME.fullmatch(raw) if isinstance(raw, str) else None
        if found is None:
            raise ValueError(
                f"{raw!r} is not a GTFS time: write HH:MM:SS, with minutes and "
                "seconds 00-59 (hours may pass 24, as in '25:30:00')."
            )
        return f"{int(found[1]):02d}{found[2]}"

    @model_validator(mode="after")
    def _parseable_by_the_headway_engine_and_forward(self) -> TimeOfDayWindow:
        # Validate with THE ENGINE'S OWN PARSER, not pandas'.
        #
        # This is not pedantry. The headway engine is gtfs-kit's
        # ``compute_stop_stats``, which reads times via ``timestr_to_seconds_0``
        # (``"HH:MM:SS".split(":")`` → int, NaN otherwise). ``pd.to_timedelta``'s
        # grammar is strictly WIDER — it happily accepts ``"7h"``, ``"0"``,
        # ``"1 day"``, and ``"07:00:00.5"`` (which even LOOKS like a time). Validating
        # with pandas therefore admits bands the engine cannot read: it matches no
        # departures, every stop is emitted with a NULL headway, the NACTO gate rejects
        # all of them, and the indicators read 0% frequent-transit access — with no
        # error anywhere. Exactly the silent-zero failure a wrapped window causes.
        #
        # Parsing with the engine's function means validator and engine CANNOT diverge.
        # (Imported lazily: this is a leaf vocabulary module and gtfs-kit is heavy.)
        from gtfs_kit.helpers import timestr_to_seconds_0

        seconds = {}
        for name, raw in (("start", self.start), ("end", self.end)):
            parsed = timestr_to_seconds_0(raw)
            if pd.isna(parsed):
                raise ValueError(
                    f"TimeOfDayWindow.{name}={raw!r} is not a GTFS time. Expected "
                    "'HH:MM:SS' — hours may exceed 24 ('25:30:00'), but nothing else "
                    "parses: not '7h', not '07:00', not fractional seconds. gtfs-kit's "
                    "compute_stop_stats reads times with int(HH):int(MM):int(SS) and "
                    "yields NaN for anything else, which would give every stop a null "
                    "headway and 0% frequent-service access, silently."
                )
            seconds[name] = float(parsed)
        if seconds["end"] <= seconds["start"]:
            raise ValueError(
                f"TimeOfDayWindow end ({self.end!r}) must be after start "
                f"({self.start!r}). A window crossing midnight must use GTFS "
                "'>24h' notation — e.g. start='22:00:00', end='30:00:00' — not a "
                "wrap-around like end='06:00:00'. gtfs-kit's compute_stop_stats "
                "filters on `start <= t <= end`, so a wrapped window matches "
                "NOTHING and every stop silently gets a null headway."
            )
        return self


#: A named TCQSM bucket, or an explicit band. A plain (non-discriminated) union:
#: the branches are structurally disjoint (string vs object), so no ``kind`` tag
#: is needed — and the SJSF schema converter strips ``discriminator`` anyway.
TimeWindow = TCQSMTimeWindow | TimeOfDayWindow


def time_window_to_hhmm(window: TimeWindow) -> tuple[str, str]:
    """Resolve a window to ``(start_hhmm, end_hhmm)`` for gtfs-kit's
    ``compute_stop_stats``. TCQSM pins its own ranges; we don't deviate."""
    if isinstance(window, TimeOfDayWindow):
        return window.start, window.end
    return _TCQSM_HOURS[window]


def time_window_to_days(window: TimeWindow) -> tuple[DayOfWeek, ...]:
    """The service days a window implies, when the operator does not override
    them via ``GtfsLoaderParams.service_days``.

    A TCQSM bucket is day-scoped by construction, so the day comes from the
    standard: ``saturday_daytime`` means *Saturday*. Reading it back out here is
    what stops ``time_window="saturday_daytime"`` from silently measuring Monday
    to Friday. An explicit band names no day, so it defaults to weekdays."""
    if isinstance(window, TimeOfDayWindow):
        return WEEKDAYS
    return _TCQSM_DAYS[window]


def resolve_service_days(
    time_window: TimeWindow,
    service_days: tuple[DayOfWeek, ...] | None,
) -> tuple[DayOfWeek, ...]:
    """The days a reduction actually counts: the explicit override if given, else the
    days the window implies.

    **THE single source.** The loader (``GtfsLoaderParams``) and the settings page's
    days route both call this, so the days the page shows are the days the run
    counts."""
    return service_days or time_window_to_days(time_window)


def time_window_to_json(window: TimeWindow) -> str | dict[str, str]:
    """The JSON-safe form, for ``curated.feature.attributes_json``.

    The DuckDB adapter serialises attributes with a plain ``json.dumps``, which
    cannot encode a Pydantic model — persisting ``TimeOfDayWindow`` raw raises
    ``TypeError`` and kills the apply. Lives beside the other two resolvers so
    the three cannot drift."""
    if isinstance(window, TimeOfDayWindow):
        return window.model_dump(mode="json")
    return window


_TCQSM_HOURS: dict[TCQSMTimeWindow, tuple[str, str]] = {
    "weekday_am_peak": ("07:00:00", "10:00:00"),
    "weekday_midday": ("10:00:00", "15:00:00"),
    "weekday_pm_peak": ("15:00:00", "18:00:00"),
    "weekday_evening": ("18:00:00", "22:00:00"),
    # The cross-midnight bucket, encoded as 22:00→30:00 rather than 22:00→06:00.
    # This is the GTFS >24h convention (a 01:00 trip belongs to the previous
    # service day) and it is the ONLY correct encoding: gtfs-kit filters on
    # `start <= t <= end`, so a literal wrap would match nothing.
    "weekday_night": ("22:00:00", "30:00:00"),
    "saturday_daytime": ("09:00:00", "18:00:00"),
    "sunday_daytime": ("09:00:00", "18:00:00"),
}

_TCQSM_DAYS: dict[TCQSMTimeWindow, tuple[DayOfWeek, ...]] = {
    "weekday_am_peak": WEEKDAYS,
    "weekday_midday": WEEKDAYS,
    "weekday_pm_peak": WEEKDAYS,
    "weekday_evening": WEEKDAYS,
    "weekday_night": WEEKDAYS,
    "saturday_daytime": ("saturday",),
    "sunday_daytime": ("sunday",),
}


# NOTE — there is deliberately NO frequency-threshold vocabulary here.
#
# A ``NACTOFrequencyClass`` Literal + a ``threshold_class`` loader param used to live
# in this module. It was a NO-OP: the GtfsLoader must emit EVERY stop (the
# ``sp_distance_pt_gtfs_any_m`` producer needs all of them), so it can never legitimately
# gate on frequency, and the two producers that DO gate —
# ``sp_distance_pt_gtfs_freq_{20,30}_m`` — read ``headway_min`` against their own
# slug-encoded cutoff and never looked at ``threshold_class``. Setting it changed no
# indicator, anywhere; it moved one Explore popup checkmark. The docs meanwhile promised
# "stops with headway_min ≤ this pass the indicator gate", so an operator reproducing
# Boeing & Higgs (2022) would set ``frequent_30``, get identical numbers, and never know.
#
# The threshold belongs to whoever CONSUMES the headway, not to the loader that measures
# it: the indicators own theirs (slug-encoded, per "different formula → different slug"),
# and the map's frequent-service label is a client-side classification of ``headway_min``
# (and, under the methodology's coverage gate, ``service_coverage``: ``tooltip.ts``
# ``fmt.headwayClass``). The loader's job is to emit them.
#
# A project that genuinely needs a different cutoff (≤25 min) needs a new indicator slug,
# not a loader knob.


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
"""GTFS spec ``route_type`` values a project can select. A feed may also use the
extended types (100-1700, Google's HVT table; Swiss and German feeds do): legacy
has no mode for them; with ``extended_route_types="base_mode"`` each counts as its
base mode (:func:`base_route_type`)."""

#: The base ``route_type`` of each hundred of Google's extended route types, as the
#: Settings page reads them (``modesOf`` in ``svelte/src/lib/api/gtfs.ts``): railway
#: (100), coach (200), suburban railway (300), urban railway (400), metro (500),
#: underground (600), bus (700), trolleybus (800), tram (900), water transport (1000),
#: ferry (1200), aerial lift (1300), funicular (1400). Air (1100), taxi (1500), self
#: drive (1600) and miscellaneous (1700) have none.
_EXTENDED_BASE = {
    1: 2,
    2: 3,
    3: 2,
    4: 1,
    5: 1,
    6: 1,
    7: 3,
    8: 11,
    9: 0,
    10: 4,
    12: 4,
    13: 6,
    14: 7,
}
#: The extended types whose base is not their hundred's: the urban railway's monorail.
_EXTENDED_OWN = {405: 12}


def base_route_type(route_type: int) -> int | None:
    """``route_type`` itself below 100; an extended one's base type, or None."""
    if route_type < 100:
        return route_type
    return _EXTENDED_OWN.get(route_type, _EXTENDED_BASE.get(route_type // 100))


__all__ = [
    "DAYS_OF_WEEK",
    "WEEKDAYS",
    "DayOfWeek",
    "base_route_type",
    "RouteType",
    "TCQSMTimeWindow",
    "resolve_service_days",
    "TimeOfDayWindow",
    "TimeWindow",
    "time_window_to_days",
    "time_window_to_hhmm",
    "time_window_to_json",
]
