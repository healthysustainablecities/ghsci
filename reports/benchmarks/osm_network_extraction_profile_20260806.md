# OSM PBF network extraction performance — Chivasso

Date: 2026-08-06

## Finding

OSMnx is not the bottleneck. `NetworkLoader` reads the original 586 MB regional
PBF even though `OsmLoader` has already created a 3.89 MB, reference-complete AOI
extract covering the buffered region plus the 500 m OSMnx guard. Three complete
scans of the regional PBF account for 170.5 of the measured 172.9 seconds.

The latest production data-preparation phase confirms the profile: its OSM task
took 103.86 seconds, then its network task took 164.32 seconds. The network
manifest records `source_bytes=586008760` and `source_passes=3`.

## Controlled results

Hardware/runtime: local macOS arm64 development machine, Python 3.13, pyosmium
4.3.1, OSMnx 2.1.1. Region: Chivasso with the configured 1,600 m acquisition
buffer and OSMnx's 500 m guard. Profile: `ghsci_pedestrian`.

| Input/path | Input size | Seed scan | Way filter | XML write | OSMnx | Total | Peak RSS |
|---|---:|---:|---:|---:|---:|---:|---:|
| Current network path: original regional PBF | 586.01 MB | 79.58 s | 23.33 s | 67.60 s | 1.99 s | 172.90 s | 685 MiB |
| Existing upstream AOI PBF | 3.89 MB | 0.40 s | 0.15 s | 0.35 s | 1.97 s | 2.89 s | 390 MiB |
| Native-osmium smart AOI PBF | 3.08 MB | 0.29 s | 0.14 s | 0.27 s | 1.98 s | 2.70 s | 368 MiB |

All three paths produced 3,665 nodes, 10,124 directed edges, and the exact same
canonical semantic graph SHA-256:

`24fa946c097b813426ff61ac543c373757df645f413a52bad7b991cb8f91912e`

The result proves that reusing the prepared AOI PBF preserves the complete
OSMnx graph content for this production fixture, not merely its counts.

## AOI extraction alternatives

| Extractor | Regional PBF → AOI PBF | Peak RSS | Output | Assessment |
|---|---:|---:|---:|---|
| Current Python/pyosmium `IdTracker` | 98.75 s | 2.19 GiB | 3.89 MB | Correct, already paid by `OsmLoader`, but slow |
| `osmium extract --strategy smart --option types=any` | 1.72 s | 3.57 GiB | 3.08 MB | Exact network parity and ~57× faster, but materially higher memory and a system-binary dependency |

Native osmium's advertised header bounds are rounded to PBF coordinate
precision. A strict float containment comparison rejected the exact requested
bounds by sub-metre rounding. A production implementation must use the typed
extract manifest's exact requested bounds as the authority and treat header
bounds as a tolerance-based integrity check.

## Implemented architecture

1. **Persist and reuse one prepared AOI PBF.** `OsmLoader` atomically promotes
   the reference-complete PBF independently of its GeoParquet and publishes a
   strictly validated manifest through `StandardizedAsset.metadata_json`. The
   generic runner protocol remains unchanged.
2. **Make the network loader consume the prepared asset.** The raw PBF SHA and
   acquisition metadata are retained for lineage, while graph identity uses the
   prepared PBF, profile/filter version, region, OSMnx version, and builder
   version. Missing or malformed prepared-asset metadata fails closed; there is
   no raw-PBF compatibility path.
3. **Carry a typed coverage manifest.** It records exact requested bounds, raw and
   prepared SHA-256, source replication timestamp, extractor/version, relation
   completeness strategy, and byte/object counts. The network validates byte
   size, checksum, raw lineage, and guarded-area containment before reading.
4. **Keep the current sparse network selector.** On a city-sized prepared PBF it
   costs under one second and keeps the GHSCI profile predicate as the only tag
   semantics authority. OSMnx remains the only graph-semantics engine.
5. **Expose cache and provenance telemetry.** Prepared-asset logs and metadata
   expose cache hit, preparation duration, bytes in/out, strategy, and hashes;
   network manifests retain extraction counts, bytes, and semantic graph hash.
   The controlled Chivasso benchmark remains the performance/parity gate.

## Expected impact

The network task falls from about 164–173 seconds to roughly 3 seconds on the
measured Chivasso run: approximately 57–61× faster. Reusing the current clip
also reduces the combined OSM-plus-network portion of the production run from
about 268 seconds to about 107 seconds without adding a package or executable.

## Possible future work (not in the implementation plan)

Native `osmium extract` could reduce AOI preparation further, but it is
explicitly out of scope for the current improvement. Reconsider it only if the
remaining upstream preparation time becomes operationally important, and only
after representative parity, container-memory, packaging, and admission-control
gates address the measured 3.57 GiB peak RSS and system-binary dependency.
