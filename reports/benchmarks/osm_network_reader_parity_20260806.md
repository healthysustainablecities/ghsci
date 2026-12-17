# OSM network-reader parity and performance — Las Palmas

> Historical record (2026-08-06). The benchmark it cites (`scripts/benchmark_network_readers.py`) now lives in git history only.

Date: 2026-08-06

## Decision and implementation status

The former `pyrosm -> OSMnx` path is **not parity-safe** and must not replace
the OSMnx/Overpass reference when reproducible GHSCI network results are
required. It is faster only because it constructs a materially smaller and
semantically different graph.

GHSCI now implements the preferred direction: a **complete PBF extract
filtered before ingestion, followed by OSMnx graph construction and OSMnx's
buffer/truncate/simplify sequence**. Production uses a sparse three-pass,
complete-way extractor and one OSMnx graph path. Pyrosm and the live Overpass
backend have been removed from network construction. The bundled historical PBF
remains unsuitable for full-region benchmarking because it does not cover the
requested buffered AOI and contains incomplete ways; production rejects it.

## Controlled same-elements result

To isolate serialization from source coverage, the benchmark selected one
identical set of 82,515 complete OSM nodes and 12,744 OSM ways from the PBF. It
represented those elements once as OSM XML (the local-PBF path) and once as an
Overpass-style JSON response, then ran both through the same OSMnx graph
construction and spatial-processing sequence.

The outputs are the same graph:

- 16,231 nodes in both graphs; exact node-set equality.
- 45,198 directed edges in both graphs; exact keyed `(u, v, key, osmid)`
  multiset equality.
- Exact directed and undirected topology equality.
- All 16,231 `street_count` values equal.
- Total edge length equal: `3,806,680.3227856243` metres.
- Exact canonical semantic-content hash equality, including projected node
  coordinates, edge geometries, and all graph/node/edge attributes:
  `db213cbf6b021268bb6d19c0197015bb3c7ccdf2200130917a3941ce73e12bb7`.

OSMnx's set-derived aggregate attributes (for example multi-valued `osmid` or
`name`) were canonically sorted before hashing because their list order carries
no graph semantics. No numeric tolerance was needed for this test.

This empirically establishes that PBF/XML versus Overpass/JSON does not change
the resulting OSMnx graph when both contain the same elements and use the same
pipeline.

## Implemented production benchmark

After implementation, the maintained harness was run against the exact current
Geofabrik extract selected by the application for Las Palmas:

- Source: `canary-islands-260805.osm.pbf`, 59,623,760 bytes.
- Replication timestamp: `2026-08-05T20:21:23Z`.
- Runtime: OSMnx 2.1.1 (latest stable release on 2026-08-06).
- Production sparse extraction: 429,733 AOI seed nodes; 78,180 complete-way
  nodes; 13,867 selected ways; 14,370,318-byte XML.
- Final graph: 11,966 nodes and 34,218 directed edges.
- Production XML wall time: 22.50 s; observed peak RSS: 839.1 MiB.
- JSON parity oracle wall time: 22.76 s; observed peak RSS: 873.0 MiB.
- Exact node, keyed-edge, directed/undirected topology, `street_count`, length,
  and canonical semantic-content equality.
- Shared semantic SHA-256:
  `74d3eca464ecbf07d602fe0ff7417decffc6b59ebd55df4fd59ce9f05f53e902`.

These are single isolated runs intended as an implementation acceptance check,
not a multi-machine capacity forecast. The machine-readable result is
`osm_network_pbf_osmnx_20260806.json` beside this report.

## Fixture and method

- Region: `las_palmas_urban_study_region.geojson`, expanded by the configured
  5,000 m acquisition buffer.
- Reference: OSMnx 2.1.0 `graph_from_polygon`, GHSCI pedestrian filter,
  historical Overpass date `2023-02-21T00:00:00Z`, using the existing cached
  Overpass response. Network transfer time is therefore excluded.
- Former offline path: Pyrosm 0.11.0 selection/segmentation followed by the
  former GHSCI OSMnx conversion, simplification, component pruning, and
  projection.
- Experimental offline path: filter the PBF with the GHSCI Overpass predicate,
  emit reference-complete OSM XML, use OSMnx `graph_from_xml`, then reproduce
  `graph_from_polygon`'s 500 m guard buffer, truncation, simplification, final
  truncation, and `street_count` sequence.
- Isolation: each method ran in a fresh subprocess. Wall time and peak RSS were
  observed externally at 20 ms intervals. Performance values below are medians
  of three runs.
- Runtime: Python 3.13.1, OSMnx 2.1.0, Pyrosm 0.11.0, GeoPandas 1.1.4,
  NetworkX 3.6.1, macOS 15.6.1 arm64.

## Parity result

| Method | Nodes | Directed edges | Total edge length | Node Jaccard vs reference | Directed-topology Jaccard vs reference |
|---|---:|---:|---:|---:|---:|
| OSMnx / cached Overpass reference | 22,756 | 62,554 | 5,428.2 km | 1.000 | 1.000 |
| Former Pyrosm -> OSMnx | 17,128 | 23,620 | 1,995.1 km | 0.707 | 0.356 |
| Experimental PBF -> OSMnx | 16,231 | 45,198 | 3,806.7 km | 0.712 | 0.720 |

Neither offline route produces the exact reference graph. Compared with the
reference, the former Pyrosm path has 6,231 reference-only nodes, 603
Pyrosm-only nodes, and 63.25% less total edge length. It also loses OSM way IDs,
does not populate OSMnx `street_count`, and does not reproduce the reference's
bidirectional walking-edge semantics.

The experimental OSMnx path shares 45,116 exact directed `(u, v, osmid)` edges
with the reference. Of 16,219 common nodes, 16,166 (99.67%) have the same
`street_count`. Its remaining difference is dominated by the source fixture,
not by OSMnx normalization.

An additional fully interior AOI test, with both offline methods reading the
same PBF, also failed parity: 0.784 node Jaccard and 0.425 directed-topology
Jaccard. This isolates real Pyrosm adapter differences from the historical
Overpass/PBF coverage mismatch.

## Fixture defects that prevent an exact PBF/reference verdict

- PBF header bounds: `(-15.5432594, 28.0097513, -15.3788715, 28.1962132)`.
- Effective OSMnx query bounds: approximately
  `(-15.5523657, 27.9781367, -15.3477312, 28.2211507)`.
- The PBF is therefore clipped inside the required acquisition area on every
  side.
- The parity extractor found and rejected 185 pedestrian-filter-matching ways
  with missing referenced nodes. OSMnx correctly refuses these as an invalid
  graph input; the current Pyrosm adapter silently drops their dangling edges.
- The PBF replication timestamp is `2023-02-21T03:31:14Z`, while the configured
  Overpass reference is `2023-02-21T00:00:00Z`.

An exact parity gate requires the same timestamp and a PBF produced with
complete-way semantics over the effective AOI plus guard buffer.

## Performance result

| Method | Median wall time | Three-run range | Median peak RSS | Three-run range |
|---|---:|---:|---:|---:|
| OSMnx / cached Overpass reference | 10.47 s | 10.22–10.75 s | 834.9 MiB | 830.1–836.9 MiB |
| Former Pyrosm -> OSMnx | 5.17 s | 5.14–5.56 s | 929.0 MiB | 872.1–954.4 MiB |
| Experimental PBF -> OSMnx | 8.06 s | 7.80–8.56 s | 723.8 MiB | 718.3–737.3 MiB |

The former Pyrosm path is about 51% faster than the warm-cache reference, but
uses about 11% more peak memory and returns only 38% as many directed edges.
This is not a valid performance win. The experimental path is about 23% faster
and uses about 13% less peak memory than the warm-cache reference in this
fixture, while returning 72% as many directed edges. These numbers must be
rerun on a coverage-complete, timestamp-matched fixture before selecting a
production implementation.

Cold Overpass acquisition was intentionally excluded: it measures a remote
service and network conditions, not local graph construction. Production
latency should report acquisition and graph-build stages separately.

## Production acceptance gate

1. Generate or obtain a region-complete PBF at the exact reference timestamp,
   covering the acquisition polygon plus OSMnx's 500 m guard buffer. Enforce
   complete ways and referenced nodes during extraction.
2. Apply one canonical GHSCI tag predicate to both sources; do not maintain
   divergent Overpass regex and Pyrosm exclusion lists.
3. Let OSMnx perform raw graph creation, bidirectionality, length calculation,
   simplification, boundary truncation, component selection, and
   `street_count`. Reader adapters must not define network topology.
4. Require exact node-ID and `(u, v, osmid)` topology parity on the controlled
   fixture. Compare geometry/length with numeric tolerances rather than byte
   equality. Fail loudly on incomplete ways or missing metadata.
5. Benchmark at least three isolated repetitions at small, representative, and
   large-city scales. Record acquisition time, graph-build time, peak RSS,
   temporary-disk bytes, and final graph size independently.

Run the maintained production-vs-oracle benchmark with a coverage-complete PBF:

```bash
.venv/bin/python scripts/benchmark_network_readers.py \
  --pbf /path/to/complete-timestamped.osm.pbf \
  --methods pbf_osmnx_xml pbf_osmnx_json \
  --results-dir /tmp/ghsci-network-reader-benchmark
```
