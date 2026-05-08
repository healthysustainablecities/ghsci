"""Open-space taxonomy vocabularies (M8 slice 5 Layer 1).

Per the slice-5 industry-research validation: the v2 OpenSpaceLoader
adopts EXTERNAL vocabularies rather than inventing GHSCI-specific
ones, so curated.feature rows are cross-walkable to other tooling
without a dialect-translation layer:

* ``OpenGreenspaceFunction`` — UK Ordnance Survey "Open Greenspace"
  ``function`` enum (10 classes). Most-cited authoritative public-
  space classification in WHO Healthy Cities + active-living
  literature (Mavoa, Sugiyama, Giles-Corti). Aligns naturally with
  the indicator pipeline's "is this a place a person walks to for
  recreation?" question.
  Reference: https://www.ordnancesurvey.co.uk/products/os-open-greenspace

* ``PubAccess`` — USGS PAD-US (Protected Areas Database) ``Pub_Access``
  enum: ``OA`` (open access), ``RA`` (restricted access — open with
  conditions), ``XA`` (closed to the public), ``UK`` (unknown).
  Replaces the legacy v0 boolean ``public_access`` flag, which threw
  away the genuine "restricted access" case (school grounds open
  weekends, members-only commons) that WHO indicators care about.
  Reference: https://www.usgs.gov/programs/gap-analysis-project/science/pad-us-data-overview

The legacy GHSCI v0 used a single anonymous "Area of Open Space"
class plus a boolean ``public_access``. The legacy YAML
(``data/who_open_space_legacy.yaml``) ports those semantics 1:1 by
mapping every legacy AOS to ``function="public_park_or_garden"`` +
``pub_access="OA"``. The v2 YAML
(``data/who_open_space_v2.yaml``) uses the wider OS Open Greenspace
vocabulary so operators can distinguish allotments / play spaces /
playing fields / cemeteries / etc. as separate kinds.

Both YAMLs reference the vocabulary via the ``taxonomy`` field at
the top of the file; the loader validates the declared kind ids
against the corresponding enum at YAML-load time and raises loud
on typos.
"""

from __future__ import annotations

from typing import Literal

# ---------------------------------------------------------------------
# Layer 1 vocabularies (pinned external references; do NOT edit
# without bumping a major schema_version on the consuming YAMLs).
# ---------------------------------------------------------------------

OpenGreenspaceFunction = Literal[
    # UK Ordnance Survey "Open Greenspace" `function` enum, verbatim.
    "public_park_or_garden",
    "play_space",
    "playing_field",
    "religious_grounds",
    "allotments_or_community_growing_spaces",
    "bowling_green",
    "cemetery",
    "golf_course",
    "other_sports_facility",
    "tennis_court",
]
"""The 10-class OS Open Greenspace `function` taxonomy. Slice-5
canonical kind ids reference these directly. Legacy mode maps the
single v0 AOS class to ``public_park_or_garden``."""


PubAccess = Literal[
    # PAD-US Pub_Access enum, verbatim.
    "OA",  # Open Access
    "RA",  # Restricted Access (open with conditions, e.g., daylight only)
    "XA",  # Closed to the public
    "UK",  # Unknown
]
"""PAD-US public-access enum. The architecture-recommended replacement
for the legacy boolean `public_access` flag — preserves the
indicator-relevant "restricted access" case rather than collapsing
it into either OA or XA."""


# Legacy → v2 mappings used by the legacy-replication YAML's loader
# adapter. Operators porting from v0 end up with v2-shaped curated
# rows even when running the legacy YAML.

LEGACY_AOS_FUNCTION: OpenGreenspaceFunction = "public_park_or_garden"
"""Legacy v0 had one anonymous AOS class — map it to
``public_park_or_garden`` (the catch-all OS class)."""

LEGACY_PUBLIC_ACCESS_TRUE: PubAccess = "OA"
LEGACY_PUBLIC_ACCESS_FALSE: PubAccess = "XA"
"""Legacy v0 boolean public_access maps onto OA/XA. Restricted-access
(RA) is unreachable from the legacy semantics — operators wanting RA
must migrate to the v2 YAML."""


__all__ = [
    "LEGACY_AOS_FUNCTION",
    "LEGACY_PUBLIC_ACCESS_FALSE",
    "LEGACY_PUBLIC_ACCESS_TRUE",
    "OpenGreenspaceFunction",
    "PubAccess",
]
