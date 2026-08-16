# Vectorized Loader Architecture

**Status:** normative for new or materially changed vector loaders
**Technology review:** 2026-08-15
**Deployment constraint:** in-process Python and DuckDB; no external spatial server

This document defines the default architecture for vector ingestion and
derivation. It generalizes the production paths used by `OpenSpaceLoader`,
`PoiLoader`, `RasterGridLoader`, and `SamplePointLoader`. A new loader must use
this pipeline or record a measured, correctness-preserving reason for a
different design.

The objective is not “use Arrow everywhere” as a slogan. The objective is to
keep data columnar and bounded, push selective work to the source, cross the
Python/native boundary in bulk, and preserve scientific identity exactly.

## 1. 2026 technology decision

The selected stack is the strongest mature in-process option for this app:

| Responsibility | Default | Reason |
|---|---|---|
| Parquet scan, relational predicates, staging, persistence | DuckDB | Projection/filter pushdown, Arrow interchange, vectorized SQL, transactional local persistence |
| Typed batch interchange | Apache Arrow `RecordBatch` / `RecordBatchReader` | Bounded streaming, contiguous buffers, language-neutral schemas |
| Native in-memory geometry | GeoArrow where the operation and consumer support it | Packed coordinates/offsets avoid serialization and expose compute-friendly buffers |
| Interoperable geometry boundary | Binary WKB in an Arrow `Binary` column | Universally supported by the current DuckDB spatial/GEOS boundary; never hex WKB |
| Geometry algebra | Shapely 2 ufuncs over arrays | Vectorized GEOS calls, bulk predicates, coordinate-array access |
| Transient spatial candidate search | Shapely `STRtree` for planar geometry; SciPy `cKDTree` over unit-sphere XYZ for geographic points | Bulk indexed search without a durable external service; exact predicates remain a second gate |
| CRS transformation | one cached pyproj transformer over one coordinate buffer | One Python/native transition rather than one per geometry |
| Canonical state | project DuckDB through repository interfaces | Atomic publication, idempotency, backend abstraction |

This is deliberately not a PostGIS, Spark, Dask, or Ray architecture. Those
systems solve distributed scale or shared-service problems the current product
does not have, while adding deployment and operational dependencies. Revisit
that decision only when one project no longer fits the certified single-host
envelope after this bounded pipeline is used.

Primary capabilities reviewed:

- DuckDB performs [Parquet projection and filter pushdown](https://duckdb.org/docs/stable/data/parquet/overview).
- Arrow provides [streaming record batches and zero-copy-capable IPC](https://arrow.apache.org/docs/python/ipc.html) and native memory interfaces that avoid Python I/O overhead ([Arrow memory documentation](https://arrow.apache.org/docs/python/memory.html)).
- GeoArrow defines packed coordinate and offset buffers specifically to avoid the serialization and compute costs of WKB/WKT/GeoJSON ([GeoArrow format 0.2](https://geoarrow.org/format.html)).
- Shapely 2.1 exposes array queries and predicates through `STRtree`, including bulk `dwithin` queries ([Shapely STRtree](https://shapely.readthedocs.io/en/2.1.2/strtree.html)).
- DuckDB provides native spatial-join operators, but its persistent R-tree
  index scan currently requires a constant geometry; many-to-many loaders must
  not assume the index will accelerate their query
  ([DuckDB spatial joins](https://duckdb.org/2025/08/08/spatial-joins),
  [DuckDB R-tree indexes](https://duckdb.org/docs/stable/core_extensions/spatial/r-tree_indexes.html)).
- GeoPandas exposes GeoArrow through the Arrow C data interface when a dataframe boundary is actually required ([`GeoDataFrame.to_arrow`](https://geopandas.org/en/latest/docs/reference/api/geopandas.GeoDataFrame.to_arrow.html)).

“SOTA” here means the best mature, supported architecture for this product's
single-host workload in 2026. It does not mean adopting an experimental format
when the next production component would immediately deserialize it.

## 2. Mandatory pipeline

```mermaid
flowchart LR
    A["Parquet / canonical DuckDB"] --> B["Projection + predicate + AOI pushdown"]
    B --> C["Bounded Arrow batches"]
    C --> D["Native coordinate / binary geometry arrays"]
    D --> E["Bulk vector operations"]
    E --> F["Spatial index candidate pairs"]
    F --> G["Exact scientific predicates"]
    G --> H["Policy filters before identity and encoding"]
    H --> I["Bounded Arrow staging batches"]
    I --> J["Set-based validation + atomic DuckDB publication"]
    J --> K["Compact manifest + stage telemetry"]
```

### 2.1 Define correctness before optimizing

Pin these contracts first:

- deterministic source ordering where floating-point aggregation or first-wins
  logic can observe order;
- feature identity inputs and whether an implementation version must re-key;
- CRS at every boundary;
- topology and boundary semantics (`covers` versus `contains`, inclusive versus
  exclusive distance);
- missing-value and threshold rules;
- canonical row and relationship shape;
- a scalar or previous implementation as a test oracle.

Optimization must not silently redefine any of them.

### 2.2 Push down before decoding

The source query must select only required columns and apply, as early as
possible:

1. static attribute/taxonomy predicates;
2. geometry-family predicates;
3. AOI envelope/exact intersection;
4. any cheap validity or null gates.

Declarative rule systems should compile to parameterized SQL for pruning and
evaluate the authoritative rule implementation again after the scan. The SQL
compiler is an optimization, not the sole definition of scientific semantics.
Every grammar operator needs SQL-versus-oracle tests: exact equality for
translatable operators and proof that conservative fallbacks never remove an
oracle match. Test `NOT` and missing values explicitly because SQL has
three-valued logic. If the database and oracle use different regex engines,
push down a conservative candidate predicate and leave the exact regex to the
oracle; never assume the engines are equivalent.

Do not interpolate operator data into SQL. Bind it. Static SQL fragments may be
generated only from validated application-owned schemas.

### 2.3 Stream bounded batches

- Do not use `fetchall()` for a potentially city-scale result.
- Prefer `RecordBatchReader`; otherwise use bounded `fetchmany()` as the
  compatibility seam.
- Default staging/insert batch size is 100,000 rows. Tune from telemetry, not
  intuition, and keep the setting bounded.
- Batch-uniform values such as feature type, source, run, timestamps, and units
  remain scalars. Do not allocate a repeated Python list for each scalar.

The working-set target is `O(batch + index + required numeric arrays)`, not
`O(city rows × Python object size)`.

### 2.4 Decode and transform once

- Prefer native GeoArrow coordinate buffers for points and homogeneous geometry
  when all consumers support them.
- Otherwise carry binary WKB through Arrow and decode once at the geometry
  engine boundary.
- Hex WKB is forbidden on high-volume paths: it doubles payload bytes and adds
  per-row string objects and conversions.
- A columnar batch has one explicit geometry encoding. Mixed ``str | bytes``
  containers and first-row encoding inference are forbidden; validate the
  binary-WKB invariant at the batch boundary.
- Reproject a complete Shapely/GeoArrow coordinate array through one cached
  pyproj transformer. Never call reprojection once per feature.
- Repair validity once, immediately before the first operation that requires
  valid topology. Do not repeatedly call `make_valid` defensively.

### 2.5 Separate candidate generation from exact decisions

An index generates a superset of possible pairs; the scientific predicate makes
the decision.

- Planar transient geometry: one bulk `STRtree.query(...)` call.
- Geographic point radius: `cKDTree` over 3D unit-sphere coordinates, followed
  by the authoritative haversine/geodesic test. This is antimeridian- and
  pole-safe.
- Global overlay masks: validate and decompose the mask, bulk-query its parts,
  and overlay each candidate only with relevant parts.
- Connected components: generate indexed edges in bulk, then use union-find or
  a sparse connected-components routine.

Never use nested all-pairs loops or subtract one giant city-wide MultiPolygon
from every candidate. Never trust an index distance as a replacement for an
exact methodology threshold.

### 2.6 Filter before expensive representation

Apply analysis-area, topology, containment, nodata, and policy thresholds before:

- deterministic UUID calculation;
- WKB serialization;
- Python attribute dictionaries;
- JSON encoding;
- relationship creation.

If the generic runner filter remains as a backstop, record the exact versioned
identity of every early-applied policy. The runner may skip only identities it
recognizes exactly; changed or unknown future filters must still run. Prove
idempotence and changed-policy behavior against the generic filter.

### 2.7 Keep attributes typed until staging

High-volume loaders hold primitive columns in NumPy/Arrow arrays. If legacy code
requires a row mapping, expose a lazy `Sequence[dict]` that creates only the
requested row. JSON is constructed per bounded staging batch or set-wise in
DuckDB; a city-wide list of Python dictionaries is not an acceptable columnar
representation.

### 2.8 Persist set-wise and publish atomically

- Register one Arrow relation and use SQL joins/grouping for duplicate and
  existing-row checks; do not issue thousands of `IN (...)` queries.
- Validate foreign keys and invariants as relational operations.
- Reconcile existing rows through set-wise SQL and bounded result windows;
  never materialize city-scale geometry/JSON rows in `fetchall()` or a Python
  dictionary.
- Keep UUID generation set-wise where identity semantics permit it.
- Stage batches inside one transaction. Retire the previous generation and
  publish the new generation only when all batches and relationships succeed.
- Terminal loaders return a compact manifest, not one reconstructed Python row
  per inserted feature. A loader may materialize applied rows only when a known
  downstream loader consumes them in-process.

Repository interfaces remain the architectural boundary even when the DuckDB
adapter uses Arrow and SQL internally.

## 3. Reference implementations

| Pattern | Reference |
|---|---|
| Predicate-pushed bounded OSM scan | `src/ghsci/loaders/builtins/_osm_parquet.py` |
| Full declarative-rule SQL pushdown with Python oracle | `src/ghsci/loaders/builtins/poi.py` |
| Vector coordinate reprojection | `src/ghsci/spatial/geo.py::reproject_many` |
| Decomposed mask + bulk STRtree overlay | `src/ghsci/loaders/builtins/open_space.py::_build_open_spaces` |
| Geographic indexed candidate pairs | `src/ghsci/loaders/builtins/_poi_conflation.py::_candidate_pairs` |
| Typed lazy attributes + early policy gate | `src/ghsci/loaders/builtins/sample_point.py` |
| Set-based, bounded Arrow publication | `src/ghsci/storage/duckdb/columnar_apply.py` |

These are references, not copy-paste templates. Extract a shared primitive when
a second loader needs exactly the same semantics; do not create a premature
framework that hides loader-specific methodology.

## 4. Loader sizing and allowed contracts

| Final output size | Default output contract |
|---:|---|
| under 50,000 rows and measured cheap | `CuratedWriteBatch` rows are acceptable; source scan and spatial work still follow this standard |
| 50,000–500,000 rows | columnar arrays and bounded Arrow persistence expected |
| over 500,000 rows or peak RSS over 1 GiB | columnar/streaming contract mandatory; row materialization requires an approved exception |

These are review triggers, not permission to ignore profiling. A 5,000-feature
loader can still be slow if it reads five million irrelevant source geometries
or performs quadratic conflation.

## 5. Required telemetry

Every vector loader records durable stage timings and counts in
`batch.details_json.performance`:

```json
{
  "pipeline": "<loader>_vectorized_vN",
  "stages_seconds": {
    "source_scan_decode": 0.0,
    "reproject": 0.0,
    "candidate_index": 0.0,
    "exact_predicates": 0.0,
    "policy_filter": 0.0,
    "encode": 0.0
  },
  "counts": {
    "source_rows": 0,
    "candidates": 0,
    "features": 0
  }
}
```

Use meaningful loader-specific stage names, but always report source candidates,
final features, and expensive boundary transitions. Worker telemetry supplies
wall time, RSS, faults, and spill; loader details explain the wall time.

## 6. Verification gates

A vector-loader performance change is incomplete without:

1. semantic parity against the oracle on ordinary and adversarial fixtures;
2. deterministic identity and ordering tests;
3. normalized geometry equality or a documented scientific tolerance;
4. relationship and canonical database equality;
5. exact SQL-pushdown parity where supported and no-false-negative candidate
   parity for conservative operators;
6. boundary cases: empty, invalid, missing attributes, thresholds, overlapping
   containers, antimeridian/poles where geographic distance is involved;
7. a multi-batch persistence contract test;
8. cold and warm benchmarks on a representative real artifact;
9. peak RSS and no-swap evidence on deployment-class hardware;
10. a regression threshold in CI or the scheduled benchmark suite.

Warm identical application should normally resolve through the durable manifest
without executing the loader data path.

## 7. Review checklist

Before approving a new vector loader, answer yes to all applicable items:

- [ ] Selective predicates and required columns are pushed into the source scan.
- [ ] The source result is bounded; no unbounded `fetchall()` is present.
- [ ] Geometry is native or binary, never hex in the high-volume working set.
- [ ] CRS transformation crosses Python/native boundaries once per array/batch.
- [ ] Geometry algebra uses Shapely ufuncs or justified indexed scalar work.
- [ ] Pair generation is indexed and exact decisions are a second gate.
- [ ] Policy filters precede UUID/WKB/JSON/relationship creation.
- [ ] Attributes remain typed or lazy until a bounded staging batch.
- [ ] Persistence uses Arrow relations and set-based SQL in one transaction.
- [ ] Terminal results do not reconstruct unused Python rows.
- [ ] Stage timings, counts, RSS, and spill are observable.
- [ ] Parity, adversarial, multi-batch, real-artifact, and memory gates pass.

## 8. Prohibited defaults

The following require benchmark evidence and an architecture exception:

- GeoPandas construction merely to call one Shapely operation;
- Python dictionaries or Pydantic models per row above the sizing threshold;
- hex WKB in source scans or columnar staging;
- per-feature `pyproj`, geometry decode, or database calls;
- nested all-pairs spatial loops;
- one global complex overlay geometry applied to every candidate;
- filtering after identity and serialization when the filter inputs are already
  available;
- reconstructing applied rows for a terminal loader;
- adding an external server to compensate for an unprofiled local algorithm.

The exception record must include the benchmark, parity evidence, expected data
envelope, and a removal/review condition.
