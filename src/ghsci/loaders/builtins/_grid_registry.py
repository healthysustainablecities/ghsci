"""The immutable canonical analysis-grid registry (Track B / Phase 2).

Implements the grid contract signed off in
``docs/adr/0002-phase-0-canonical-population-grid-decision-record.md``:

- ``GridDefinition`` — **geometry only** (CRS, cell size, origin, axis convention,
  schema/definition version). Never product, vintage, band, value semantics, nodata
  sentinel, allocation algorithm or provenance: those live on the allocation, not the grid.
- ``grid_id`` — the content digest of that canonicalised geometry. A grid is *identified by
  what it is*, so two projects that independently declare the same lattice get the same id,
  and any change to the lattice is a different id rather than a silent redefinition.
- ``cell_key`` / ``record_ref`` — the durable scientific join key and the storage-facing
  record reference. ``cell_key`` is what survives a re-apply; the feature UUID does not
  (the SCD change-branch mints a fresh uuid4 on changed content).
- ``congruence`` — the runtime lattice-congruence test that decides whether a source raster
  may take the exact integer block-sum path. A *measured gate*, never an assumption about a
  product: a vintage that drifts off-frame must fall back to fractional allocation rather
  than silently sum whole pixels into the wrong cells.

Indices are **signed**. The lattice is anchored at the CRS origin (lon 0°, lat 0° for
Mollweide), so anything west of the prime meridian or north of the equator indexes negative
— the GHS-POP tile the project ships sits at ``col=-20410, row=-40000``. The alternative
(anchoring at the domain corner so indices are non-negative) is not available: the Mollweide
domain half-extents are not whole multiples of the cell size, so a corner-anchored lattice
lands ~95.7 m off GHS-POP's native grid and destroys the block-sum fast path. See ADR 0002.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from ghsci._hashing import tagged_digest

# Origins and cell sizes are quantised to integer NANOMETRES before hashing. Floats that
# are equal must hash equal; ``0.1 + 0.2`` style drift in a config round-trip must not mint
# a new grid identity. Nanometre resolution is ~11 orders below any cell size we use.
_NM = 1_000_000_000

# Comparisons of a raster's affine against the lattice are resolution-relative: a tolerance
# expressed in metres would be meaningless across 100 m and 1 km grids.
_CONGRUENCE_RTOL = 1e-9


def _quantise(value: float) -> int:
    """Metres → integer nanometres (the hashed, comparison-stable representation)."""
    return int(round(float(value) * _NM))


@lru_cache(maxsize=32)
def _normalised_crs(crs_id: str) -> str:
    """A stable textual CRS identity: ``AUTHORITY:CODE`` when the CRS is registered,
    else canonical PROJJSON.

    Never raw WKT — GDAL/PROJ emit version-dependent WKT for the same CRS, so hashing it
    would change ``grid_id`` on a library upgrade and orphan every existing cell.
    """
    import pyproj

    crs = pyproj.CRS.from_user_input(crs_id)
    authority = crs.to_authority()
    if authority is not None:
        return f"{authority[0]}:{authority[1]}"
    return crs.to_json(pretty=False)


@lru_cache(maxsize=32)
def _crs_equivalent(a: str, b: str) -> bool:
    import pyproj

    return bool(pyproj.CRS.from_user_input(a).equals(pyproj.CRS.from_user_input(b)))


@dataclass(frozen=True)
class CongruenceResult:
    """Outcome of the lattice-congruence test, with the residuals worth stamping into
    lineage so a drifting product is visible rather than merely rerouted."""

    ok: bool
    reasons: tuple[str, ...] = ()
    block_rows: int | None = None
    block_cols: int | None = None
    residual_x_m: float | None = None
    residual_y_m: float | None = None

    def __bool__(self) -> bool:  # pragma: no cover - trivial
        return self.ok


@dataclass(frozen=True)
class GridDefinition:
    """An immutable, content-addressed analysis lattice.

    Only the fields below participate in ``grid_id``. ``valid_domain`` is deliberately
    NOT hashed: it is a pure function of ``crs``, so hashing it would add no information
    while giving a second place for the identity to drift.
    """

    crs: str
    cell_size_m: float
    origin_x_m: float = 0.0
    origin_y_m: float = 0.0
    # Bookkeeping ONLY — see ``canonical``. These are NOT part of ``grid_id``: a cell's
    # identity is the ground it covers, not the revision of the record describing it.
    schema_version: int = 1
    version: int = 1

    def __post_init__(self) -> None:
        if not (self.cell_size_m > 0.0) or not math.isfinite(self.cell_size_m):
            raise ValueError(
                f"GridDefinition: cell_size_m must be finite and positive, got "
                f"{self.cell_size_m!r}."
            )
        for name in ("origin_x_m", "origin_y_m"):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(
                    f"GridDefinition: {name} must be finite, got "
                    f"{getattr(self, name)!r}."
                )

    # ---- identity ----------------------------------------------------

    @property
    def canonical(self) -> dict[str, Any]:
        """The exact payload ``grid_id`` digests: **geometry, and nothing else.**
        Quantised, CRS-normalised, no floats.

        ``schema_version`` and ``version`` are deliberately EXCLUDED. They describe the
        registry record, not the piece of the earth a cell covers, and hashing them would
        mean that bumping a schema version — the most routine thing that happens to a
        schema — re-keys every geometrically identical cell, invalidating scenario deltas
        (which carry ``source_record_ref`` by value), cached tiles and stored indicator
        joins for zero geometric reason.
        """
        return {
            "crs": _normalised_crs(self.crs),
            "cell_size_nm": _quantise(self.cell_size_m),
            "origin_x_nm": _quantise(self.origin_x_m),
            "origin_y_nm": _quantise(self.origin_y_m),
            # Pinned so a future lattice with a different convention cannot collide with
            # this one's identity: x east-positive, y north-positive, row southward.
            "axis_convention": "xy_east_north__row_south_col_east",
        }

    @property
    def grid_id(self) -> str:
        """Full SHA-256 hex digest of :attr:`canonical`.

        The **full** digest is persisted, not a short prefix: this is an immutable identity
        contract, and a truncated hash is a collision waiting to silently merge two
        physically different lattices."""
        return tagged_digest("ghsci.grid", self.canonical)

    def cell_key(self, row: int, col: int) -> str:
        """The durable scientific join key, in its canonical string form."""
        return f"{self.grid_id}:{int(row)}:{int(col)}"

    def record_ref(self, row: int, col: int) -> str:
        """Storage-facing ``source_record_ref`` in the canonical-grid namespace."""
        return f"g{self.grid_id}_{int(row)}_{int(col)}"

    # ---- geometry ----------------------------------------------------

    @property
    def valid_domain(self) -> tuple[float, float] | None:
        """The ellipse **semi-axes** ``(a, b)`` in CRS metres, or ``None`` when the
        projection is unconstrained.

        These are semi-axes of an ellipse, NOT a bounding box — see ``contains_point``.
        Coordinates outside the ellipse are not merely unusual: they are off the map, and
        inverse-project to infinity."""
        import pyproj

        crs = pyproj.CRS.from_user_input(self.crs)
        operation = crs.coordinate_operation
        # ``method_name`` rather than ``to_dict()["proj"]``: the latter round-trips through
        # PROJ.4, which is lossy and warns.
        if operation is None or operation.method_name != "Mollweide":
            return None
        ellipsoid = crs.ellipsoid
        if ellipsoid is None:  # pragma: no cover - a Mollweide CRS always has one
            return None
        radius = ellipsoid.semi_major_metre
        return (2.0 * math.sqrt(2.0) * radius, math.sqrt(2.0) * radius)

    def contains_point(self, x: float, y: float) -> bool:
        """Is ``(x, y)`` inside the projection's real domain?

        Mollweide's domain is the inscribed **ellipse**, not its bounding box. Testing
        ``|x| <= XMAX and |y| <= YMAX`` accepts the four corner regions, which are outside
        the map: ``(12e6, 7e6)`` satisfies the box test and inverse-projects to
        ``(inf, inf)``. Cells built there carry meaningless coordinates and areas."""
        domain = self.valid_domain
        if domain is None:
            return True
        max_x, max_y = domain
        return (x / max_x) ** 2 + (y / max_y) ** 2 <= 1.0

    def contains_cell(self, row: int, col: int) -> bool:
        """Is the WHOLE cell inside the domain? Checks all four corners.

        A cell whose centre is inside but whose corner is past the limb would still
        produce an un-invertible vertex, so containment is a property of the footprint,
        not of a representative point."""
        minx, miny, maxx, maxy = self.cell_bounds(row, col)
        return all(
            self.contains_point(x, y)
            for x, y in ((minx, miny), (minx, maxy), (maxx, miny), (maxx, maxy))
        )

    def indices_for(self, x: float, y: float) -> tuple[int, int]:
        """``(row, col)`` of the cell containing CRS point ``(x, y)``.

        Row increases **southward**, column **eastward**; both may be negative.

        Coordinates are **quantised to integer nanometres before flooring** — the same
        quantisation ``grid_id`` uses. ``floor`` is discontinuous at every cell boundary,
        so a coordinate that is 2 ULP low lands in the previous cell: measured, a
        54009→4326→54009 round trip turns ``500000.0`` into ``499999.99999999994`` and
        flips ``col`` from 5000 to 4999. No tolerance can protect a discontinuous
        function — the input has to be snapped first. A nanometre is ~11 orders below the
        cell size, so this can only ever repair round-trip noise, never move a real point
        across a boundary."""
        if not self.contains_point(x, y):
            raise ValueError(
                f"GridDefinition: point ({x}, {y}) lies outside the valid domain of "
                f"{self.crs} {self.valid_domain}. A cell there is not on the earth."
            )
        size_nm = _quantise(self.cell_size_m)
        col = math.floor((_quantise(x) - _quantise(self.origin_x_m)) / size_nm)
        row = math.floor((_quantise(self.origin_y_m) - _quantise(y)) / size_nm)
        return int(row), int(col)

    def cell_bounds(self, row: int, col: int) -> tuple[float, float, float, float]:
        """``(minx, miny, maxx, maxy)`` of cell ``(row, col)`` in CRS metres."""
        minx = self.origin_x_m + col * self.cell_size_m
        maxy = self.origin_y_m - row * self.cell_size_m
        return (minx, maxy - self.cell_size_m, minx + self.cell_size_m, maxy)

    # ---- the aligned-fast-path gate ----------------------------------

    def congruence(self, src_crs: Any, transform: Any) -> CongruenceResult:
        """Is ``transform`` an integer sub-division of this lattice, sharing its phase?

        Only when every clause holds may a caller take the exact integer block-sum path
        (each target cell = a whole *k×k* set of source pixels, no fractional weights, no
        resampling). Any failure means "use fractional allocation", never "assume it's
        close enough" — an off-by-half-pixel source would still pass a global
        conservation check while assigning every total to the wrong cell.
        """
        reasons: list[str] = []
        if not _crs_equivalent(str(src_crs), self.crs):
            reasons.append(f"CRS {src_crs} is not equivalent to grid CRS {self.crs}")
        if transform.b != 0.0 or transform.d != 0.0:
            reasons.append(
                f"raster is rotated/sheared (b={transform.b}, d={transform.d})"
            )
        # North-up, east-positive: the lattice's own convention.
        if transform.a <= 0.0 or transform.e >= 0.0:
            reasons.append(
                f"axis directions differ (a={transform.a}, e={transform.e}); "
                "expected a > 0 (east) and e < 0 (north-up)"
            )
        if reasons:
            return CongruenceResult(ok=False, reasons=tuple(reasons))

        src_x = abs(float(transform.a))
        src_y = abs(float(transform.e))
        tol_x = _CONGRUENCE_RTOL * src_x
        tol_y = _CONGRUENCE_RTOL * src_y

        # The target cell must be a whole number of source pixels — per axis, and in the
        # direction that makes a block-sum meaningful (target coarser than source).
        ratio_x = self.cell_size_m / src_x
        ratio_y = self.cell_size_m / src_y
        block_cols = int(round(ratio_x))
        block_rows = int(round(ratio_y))
        if block_cols < 1 or abs(ratio_x - block_cols) > _CONGRUENCE_RTOL * ratio_x:
            reasons.append(
                f"cell_size/source_res_x = {ratio_x!r} is not a positive integer "
                "(source coarser than the target, or non-integral) — use fractional "
                "allocation"
            )
        if block_rows < 1 or abs(ratio_y - block_rows) > _CONGRUENCE_RTOL * ratio_y:
            reasons.append(
                f"cell_size/source_res_y = {ratio_y!r} is not a positive integer "
                "(source coarser than the target, or non-integral) — use fractional "
                "allocation"
            )

        # Phase: the source origin must sit on a whole source-pixel step from the lattice
        # origin, AND target cell boundaries must land on source pixel boundaries. A
        # clipped tile can share the pixel size yet carry a different origin.
        off_x = (float(transform.c) - self.origin_x_m) / src_x
        off_y = (self.origin_y_m - float(transform.f)) / src_y
        res_x = abs(off_x - round(off_x)) * src_x
        res_y = abs(off_y - round(off_y)) * src_y
        if res_x > tol_x:
            reasons.append(
                f"source origin_x is {res_x!r} m off the lattice phase (not an integer "
                "number of source pixels from the grid origin)"
            )
        if res_y > tol_y:
            reasons.append(
                f"source origin_y is {res_y!r} m off the lattice phase (not an integer "
                "number of source pixels from the grid origin)"
            )
        if reasons:
            return CongruenceResult(
                ok=False,
                reasons=tuple(reasons),
                residual_x_m=res_x,
                residual_y_m=res_y,
            )
        return CongruenceResult(
            ok=True,
            block_rows=block_rows,
            block_cols=block_cols,
            residual_x_m=res_x,
            residual_y_m=res_y,
        )


# ---- the registry ----------------------------------------------------

#: ``g1`` — the canonical city-scale population lattice signed off in ADR 0002.
#: World Mollweide (ESRI:54009), 100 m, anchored at the CRS origin. Co-registers exactly
#: with GHS-POP's native grid (measured: its origin is a whole number of 100 m cells from
#: the CRS origin), so GHS-POP allocation is an integer block-sum with zero resampling.
G1_MOLLWEIDE_100M = GridDefinition(crs="ESRI:54009", cell_size_m=100.0)

#: The ``g1`` grain ladder (ADR 0009, discharging ADR 0002's deferred grains; every
#: 100 m step since its 2026-10 addendum). Same CRS and origin as ``g1_mollweide_100m``,
#: so every coarser cell is an exact k×k block of 100 m cells (k = 2 … 10) and of
#: GHS-POP source pixels — the nesting rule ADR 0002 requires (never 250 m).
G1_MOLLWEIDE_200M = GridDefinition(crs="ESRI:54009", cell_size_m=200.0)
G1_MOLLWEIDE_500M = GridDefinition(crs="ESRI:54009", cell_size_m=500.0)
G1_MOLLWEIDE_1000M = GridDefinition(crs="ESRI:54009", cell_size_m=1000.0)

_REGISTRY: dict[str, GridDefinition] = {
    "g1_mollweide_100m": G1_MOLLWEIDE_100M,
    "g1_mollweide_200m": G1_MOLLWEIDE_200M,
    "g1_mollweide_500m": G1_MOLLWEIDE_500M,
    "g1_mollweide_1000m": G1_MOLLWEIDE_1000M,
    **{
        f"g1_mollweide_{size}m": GridDefinition(
            crs="ESRI:54009", cell_size_m=float(size)
        )
        for size in (300, 400, 600, 700, 800, 900)
    },
}


def get_grid(name: str) -> GridDefinition:
    """Look up a registered grid by its registry name.

    The registry is append-only by contract: a definition may be ADDED, never mutated.
    Changing a lattice means minting a new name + ``grid_id``, because every cell already
    persisted under the old id refers to a different piece of the earth."""
    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(
            f"Unknown grid {name!r}. Registered grids: {sorted(_REGISTRY)}. "
            "Grids are immutable — add a new definition rather than editing one."
        ) from None


def registered_grids() -> dict[str, GridDefinition]:
    """Copy of the registry (callers must not mutate the real one)."""
    return dict(_REGISTRY)


__all__ = [
    "CongruenceResult",
    "G1_MOLLWEIDE_100M",
    "G1_MOLLWEIDE_1000M",
    "G1_MOLLWEIDE_200M",
    "G1_MOLLWEIDE_500M",
    "GridDefinition",
    "get_grid",
    "registered_grids",
]
