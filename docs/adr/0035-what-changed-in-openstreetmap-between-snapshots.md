# 35. What changed in OpenStreetMap is shown beside a comparison, not taken out of it

- **Status:** Accepted — 2026-12-24
- **Deciders:** Rossano (owner)
- **Related:** ADR 0034 (two saved snapshots are compared on the terms of the newer),
  `api/snapshot_osm.py`

## Context

The comparable change of ADR 0034 still holds the growth of OpenStreetMap: a café counts
from the day somebody maps it. No published method corrects a walkability trend for that,
and nothing in an extract tells a place that opened from one that was only then mapped.
Both snapshots keep their extract, though, so what was added and removed can be counted.

How to count it was tried on pairs of extracts of Turin, Las Palmas and London, two to
four months apart:

- Streets by object overstate change, as mappers split streets and add points to curves.
  In Turin, pieces between two points give 40 km added and 22 km removed; without the
  pieces of ways that were there before it is 22.5 and 3.4. Where the drawing itself
  differs by more than 2 m, which needs no ids, it is 21.1 and 4.2.
- Open space by object overstates it too, as parks lie inside other parks. In London the
  objects that are new cover 69 ha, and the ground gained is 12 ha.

## Decision

1. **Both extracts are read with one snapshot's settings**, the newer's, over the area
   compared, by the rules of the loaders: the streets of the network profile, each kind of
   destination, public open space. What is counted is what is mapped, before duplicates
   are merged and the network is cleaned.
2. **Streets are in kilometres.** A piece between two points is *added* if neither it nor
   its way was there, and *removed* the other way round. A new piece of a way that was
   there, or one whose points moved, is *redrawn*.
3. **Destinations are counted by OpenStreetMap object.** One that is drawn again under
   another id is both removed and added. One that moved or changed shape is redrawn. One
   that changed its kind is removed from the one and added to the other.
4. **Open space is the ground it covers,** in hectares, less what is closed to the public.
5. **It is shown, for the whole area, and corrects nothing.** The page says that added
   means mapped, not built or opened. If both snapshots hold the same extract, it says so.

## Consequences

- Nothing is downloaded and the runs are not involved, so nothing else can move.
- It is worked out when the comparison ends: 4 s for Las Palmas and 9 s for Turin, but
  over two minutes and 2 GB for London. So it has a process of its own, which keeps the
  pages quick and gives the memory back.
