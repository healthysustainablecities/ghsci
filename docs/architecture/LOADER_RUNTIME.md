# Loader execution contract

This is the runtime contract for decorated loaders. The per-loader
[specifications](specs/loaders/) own scientific methods and parameter defaults;
parameter models and spec-parity tests are authoritative for field lists.
The zone schemas in [05_DATA_PIPELINE.md](05_DATA_PIPELINE.md) describe assets,
not a mandatory three-stage execution path for every loader.

## Execution

The resolver selects classes/parameters. The DAG materializes selections once,
closes dependencies, rejects different classes with one role and orders ready
roles lexically. The decorator checks required methods and supplied hook call
shapes before registration. Importing `ghsci.loaders` registers lightweight
builtins; the resolver imports the rest. The catalog listing owns metadata,
not execution dispatch.

The runner validates parameters, resolves dynamic inputs, validates again and
composes identity before opening/reusing an ingestion. Identity includes semantic
code, computational library versions, effective parameters, upstream output
identities and source bytes. A present fingerprint hook must return a nonempty
string. Ordered file sets use versioned, unambiguous framing. POI hashes the
effective default/override taxonomy, overlay, preset version and relative preset
names with their bytes. File relocation is not a content change; feed order is.

Derived loaders use `derive_columnar` when available, otherwise `derive`.
External providers use `fetch_raw → standardize → to_curated`.
`transformation_steps` is descriptive, validated identity metadata, not dynamic
method dispatch. Standardized-contract and produced-kind declarations remain
authoring/catalog metadata, not universal runtime schema validators. Filters
precede curated-batch expectations. Each canonical write is atomic on both
engines; the whole loader chain is not one transaction.

After persistence: raw inventory → ingestion completion → best-effort manifest
publication → source pin. Manifest failure costs a future rebuild, not the
canonical write. Failure bookkeeping preserves original errors and avoids
invalidated connections. A failed retry does not rewrite a previously successful
logical ingestion as failed.

## Reuse and recovery

With caching enabled, a matching successful ingestion is reusable only if its
version-2 manifest proves current canonical digests, required output files and
existing raw/standardized assets. Canonical digests use generation tokens where
implemented, not periodic whole-table rehashes. Applied rows are loaded lazily.
No current consumer reads upstream applied relationships on reuse; that empty
compatibility collection is not a general relationship-reading API.

`RequiredArtifact` carries a generation root, existing member sizes/SHA-256 values
and an optional cache-catalog key. Network declares nodes, edges and metadata
through this shared contract. SQLite owns catalog retention touches and periodic
full-hash checks. Uncatalogued callers hash members on every reuse. Missing or
corrupt proof rebuilds; old manifests rebuild once. Damaged declared outputs
bypass file-cache hits too. Other fallbacks retain source-cache policy, including
recovery from a pinned clip after raw-extract eviction, without advancing the
already resolved source.
Repair can publish a new immutable generation path and therefore version the
network sentinel and invalidate its consumers; it must not reuse a retired row ID
or mutate an old generation to conceal that legitimate bookkeeping change.

`cache.enabled=False` bypasses manifest and file reuse. Recompute is distinct from
`check_for_updates`. A return A → B → A validates current canonical state before
rehydrating A, preserving temporal row identities and scenario references.
Manifest migrations are additive; applied SQL/checksums remain immutable.

## Deliberate boundaries

- Row batches support heterogeneous writes; columnar batches serve uniform hot
  paths. Raster `derive()` materializes the one columnar recipe.
- Applied-row construction is shared, SQL is not: DuckDB Arrow, Postgres owner
  COPY and RLS-safe unnest retain their own transaction/query responsibilities.
- Source downloads and derived artifacts have different identities/scopes. OSM
  retains provider-specific selection and validator behavior.
- Scalar raster routines remain scientific test oracles; native, metric and
  canonical grids have genuinely different geometry/allocation methods.
- Public vector geometry is normally EPSG:4326; sample points deliberately stay
  in the network's metric CRS for analytical readers.
- GTFS effective times are prepared once per feed computation and threaded
  explicitly through date gates. There is no mutable process-global feed cache.
- GHSL ZIP members stream in bounded chunks through atomic publication. Existing
  download policies apply; no arbitrary GTFS-sized tile cap is imposed.

## Deployment

Shared runner/storage/identity edits rekey all eight builtin loaders; shared
computational identity can also invalidate indicators. Activate once and budget
the initial rebuild. Do not reset user databases, jobs, source pins or analytical
data. SQLite remains control/cache metadata; spatial storage is unchanged.
Local tests and small-feed microbenchmarks are not metropolitan certification.
