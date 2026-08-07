# Turin OSM AOI extractor performance and exact-parity benchmark

Date: 2026-08-07

## Decision

Do **not** treat Pyrosm 0.12.0 or a direct `osmium extract types=any` call as an
exact legacy replacement. Both are much faster, but neither produces the same
set of OSM objects as the depth-2 pyosmium selector. A follow-up consumer-contract
test below establishes the narrower native extraction that is safe to deploy.

The production extractor was rerun from the same regional snapshot and AOI. It
reproduced the retained prepared PBF byte-for-byte, so the reference is stable
and deterministic.

## Controlled fixture

- Region: Turin's configured 1,600 m buffered acquisition bounds
- Bounding box: `[7.551191879670176, 44.98789524157253,
  7.800003472447182, 45.159112553196515]`
- Regional input: `nord-ovest-latest.osm.pbf`, 586,105,800 bytes
- Input SHA-256:
  `e704a0d0852602cf9f6293be748618a266d27b0d314a5007029154700d247cc1`
- Retained production output SHA-256:
  `a880f9074407eed54a413a93fc0b266bc4a1c466a944327f13f753e5d7913fdf`
- Runtime: macOS 15.6.1 arm64; warm filesystem cache
- Production: Python 3.13.1, python-osmium 4.3.1
- Alternative: Pyrosm 0.12.0 in an isolated Python 3.12.11 environment
- Native alternative: osmium-tool 1.18.0, libosmium 2.22.0

Wall time was measured around each fresh process with `/usr/bin/time -p`.
These are controlled local measurements, not multi-run statistical estimates.

## Performance results

| Extractor/mode | Workers | Wall time | Speed-up | Output bytes | Exact production parity |
|---|---:|---:|---:|---:|---|
| Production pyosmium `IdTracker`, depth 2 | 1 | 103.99 s | 1.00x | 18,221,209 | **PASS: byte-identical** |
| Pyrosm fast | 1 | 65.17 s | 1.60x | 45,325,863 | Fail |
| Pyrosm fast | 16 | 12.03 s | 8.64x | 45,325,863 | Fail |
| Pyrosm repacked | 16 | 37.82 s | 2.75x | 12,595,092 | Fail |
| native osmium `smart`, `types=any` | internal parallelism | 1.90 s | 54.73x | 16,044,667 | Fail |

Pyrosm's one-worker and 16-worker fast outputs were byte-identical, confirming
that its multiprocessing does not introduce nondeterminism. The repacked output
was byte-different but object-identical to Pyrosm fast. Repacking saves 72% of
Pyrosm fast's disk space but adds 25.79 seconds.

## Exact object comparison

`osmium diff --suppress-common --summary` compared decoded nodes, ways, and
relations, including ids, coordinates, tags, metadata, ordered way node lists,
and ordered relation member lists. This excludes irrelevant PBF block layout
and compression differences. A raw SHA-256 plus `cmp` check was used for the
stronger byte-identity test of the production rerun.

| Output | Nodes | Ways | Relations | Same objects | Production-only | Candidate-only | Changed payloads |
|---|---:|---:|---:|---:|---:|---:|---:|
| Production reference | 1,684,827 | 194,763 | 5,658 | — | — | — | — |
| Production rerun | 1,684,827 | 194,763 | 5,658 | 1,885,248 | 0 | 0 | 0 |
| Pyrosm | 1,116,946 | 167,930 | 4,498 | 1,289,370 | 595,878 | 4 | 0 |
| native osmium | 1,390,630 | 191,134 | 4,582 | 1,586,258 | 298,990 | 88 | 0 |

Pyrosm differs from production by 567,881 missing nodes, 26,833 missing ways,
1,164 missing relations, and four extra relations. Native osmium differs by
294,197 missing nodes, 3,629 missing ways, 1,164 missing relations, and 88 extra
relations. The zero changed-payload count means shared objects retain their
content; the failure is selection/reference-closure semantics.

The production rerun has exactly the retained file's 18,221,209 bytes and
SHA-256, and both raw `cmp` and decoded `osmium diff --quiet` return equality.

## Reference-integrity audit

`osmium check-refs -r` found no missing node references from ways in any output.
It did uncover a separate issue: none of these files is fully complete for all
relation member types.

| Output | Nodes missing from ways | Nodes missing from relations | Ways missing from relations | Relations missing from relations |
|---|---:|---:|---:|---:|
| Production | 0 | 147 | 37,853 | 1 |
| Pyrosm | 0 | 634 | 61,048 | 297 |
| native osmium | 0 | 172 | 39,495 | 773 |

The regional source itself reports 3,813 nodes, 189,179 ways, and 4,482 relations
referenced by relations but absent from the source. After depth-2 expansion the
production tracker requests 232,616 ways, but only 194,763 exist in that source;
the exact 37,853 difference explains its unresolved way references. The legacy
implementation is therefore source-maximal and way-complete, not globally
relation-complete. Its former name and manifest strategy were too broad.

## Follow-up: consumer-scoped contract

QuackOSM 0.17's parser only materializes relation geometries whose `type` tag is
`boundary` or `multipolygon`, and only consumes their way members. GHSCI's
network selector consumes ways/nodes independently. The tested consumer contract
therefore keeps complete ways intersecting the buffered AOI and completes only
those two relation types.

| Path | Extract time | Peak RSS | PBF bytes | PBF objects | QuackOSM parse |
|---|---:|---:|---:|---:|---:|
| Legacy pyosmium | 104.33 s | 2.17 GiB | 18,221,209 | 1,885,248 | 9.70 s |
| Native legacy-equivalent composition | ~9.2 s | 3.61 GiB | 18,221,334 | 1,885,248 | ~9.7 s |
| Native consumer-scoped smart extract | 1.7–1.9 s | 3.81 GiB | 13,410,415 | 1,394,977 | 9.24 s |

The native legacy-equivalent composition has zero decoded-object differences
from production; its bytes differ only because osmium packs PBF blocks
differently. More importantly, the consumer-scoped PBF and production PBF each
produced exactly 363,323 standardized Turin rows, with zero missing or additional
feature ids and zero changed tag maps or geometry bytes. It removes 490,271 PBF
objects that cannot contribute a QuackOSM geometry inside the acquisition bbox.

The accelerated backend is admitted only with at least 6 GiB available memory;
otherwise the legacy pyosmium selector remains a correctness-preserving fallback.

## Interpretation

Parallel extraction is worthwhile computationally: Pyrosm's 16 workers reduce
its own runtime by 81.5% versus one worker. But asynchronous orchestration alone
would not reduce CPU or I/O work, and replacing production with Pyrosm would
change the PBF. Native osmium is fastest because its decode, spatial selection,
id tracking, and write path stay in C++ and use three regional scans; it also
implements different relation-selection semantics.

The safe optimization is the measured consumer contract: complete buffered-AOI
ways plus complete `boundary` / `multipolygon` relation geometries, with native
osmium behind memory admission and a pyosmium fallback. Cache identity must carry
the new contract version so a legacy prepared PBF is never silently reused as a
consumer-scoped artifact.
