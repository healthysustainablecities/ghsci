# Rome columnar street-network Phase 2 — 2026-08-14

## Decision

**PASS.** `columnar_v1` is integrated as an explicit, opt-in
`NetworkLoader` backend. `legacy_osmnx_xml` remains the default. Both publish
the same `network_v1` GeoParquet contract, and existing consumers rebuild the
columnar artifact through the unchanged graph-loading boundary.

This phase does not authorize a default cutover. Representative-city
certification remains the Phase 3 gate.

## Runtime selection and fallback policy

`street_network.builder_backend` accepts:

- `legacy_osmnx_xml` — deployment-safe default;
- `columnar_v1` — opt-in single-pass, graph-free construction.

`fallback_to_legacy_on_compatibility_error` defaults to `false` and is invalid
unless `columnar_v1` is selected. When enabled, fallback is limited to:

- `columnar_backend_unavailable`;
- `columnar_simplifier_unavailable`.

Corrupt/incomplete PBFs, empty topology, invalid profiles, projection failures,
resource exhaustion, and any future parity failure fail closed. Tests prove
both the whitelist and the no-fallback cases. The requested backend, actual
backend, fallback status, and compatibility error code are persisted in
`meta.json` and the network sentinel.

## Artifact, cache, and operational contract

- The columnar path writes canonical node/edge tables directly; it does not
  construct XML or NetworkX during the build.
- Existing downstream consumers rebuild the artifact through the unchanged
  `graph_from_gdfs` boundary.
- Selecting the legacy default does not import the columnar GeoPandas/SciPy
  implementation module; its runtime footprint remains lazy and isolated.
- Cache identity includes the full validated params plus legacy builder,
  columnar builder, integration-loader, extractor, profile, PBF, geometry, CRS,
  and OSMnx versions.
- Publication retains the existing staged, checksummed, atomic promotion path.
- Existing worker cancellation semantics are unchanged; the new builder does
  not start an untracked subprocess or external service.

## Telemetry and provenance

The manifest and structured logs record:

- requested/used backend and fallback state;
- node/edge and extraction-stage counts;
- canonical scientific identity;
- per-stage seconds;
- process RSS high-water mark;
- peak DuckDB spill bytes;
- artifact checksum and source/prepared PBF lineage.

Task performance records receive the nested `network.*` stages, node/edge
counters, memory samples, and fallback count. The DuckDB working-memory cap is
768 MiB, and spill is isolated to an automatically removed per-build directory.

## Final Rome integration evidence

The final fresh-process run used the frozen 50,631,000-byte Rome PBF,
`ghsci_pedestrian`, the saved administrative polygon, and `EPSG:32633`.

- wall time: 6.518 seconds;
- columnar core: 5.913 seconds;
- peak RSS: 2,829 MiB;
- peak temporary spill: 488,669,184 bytes;
- final topology: 158,435 nodes / 452,352 directed edges;
- semantic SHA-256:
  `283240742ddf780c63fc57920bcd00ae9a46c4364219c2df6b2d2709a4dab703`.

Direct artifact comparison with the OSMnx 2.1.1 oracle is exact for node IDs,
projected coordinates, physical `street_count`, and the complete unkeyed edge
multiset of endpoints, stored length, WKB geometry, and multiplicity.

The measured columnar stages were:

| Stage | Seconds |
|---|---:|
| PBF read/filter/direction | 2.133 |
| Reader-contract validation | 0.172 |
| Guarded component | 0.333 |
| Compiled simplification | 1.358 |
| Final polygon truncation | 1.151 |
| Final component | 0.070 |
| Projection | 0.370 |
| Canonicalization | 0.285 |

## Verification

- Complete unit suite: 1,993 passed.
- Complete contract suite: 700 passed.
- Focused loader, core, adapter, resolver, configuration, and artifact suite:
  146 passed.
- Strict targeted mypy: passed.
- Targeted Ruff and formatting: passed.
- Lock and dependency gate remained unchanged from Phase 1.

The committed configuration schema and template-preview provenance were
regenerated with their canonical repository tools. Pre-commit hooks are rerun
immediately before the Phase 2 commit.
