# Frontend performance and release qualification

Status: **normative** for new or materially changed frontend code.

This document defines how GHSCI measures the Svelte application. It complements
[`18_FRONTEND_ARCHITECTURE.md`](18_FRONTEND_ARCHITECTURE.md) and ADR
[`0009-svelte5-artifact-driven-frontend.md`](../adr/0009-svelte5-artifact-driven-frontend.md).

## Measurement classes

One number cannot represent an analytical web application. Qualification uses
four independent classes:

1. **Build weight:** recursive static imports for each SvelteKit route, measured
   as raw, gzip and Brotli bytes from Vite's client manifest.
2. **Network behaviour:** request count, transferred bytes, cancellation and
   cache reuse for a deterministic artifact state.
3. **Interaction behaviour:** INP, long tasks, metric-switch latency and map
   frame continuity in Chromium.
4. **Memory behaviour:** peak and retained JS heap across repeated large-result
   transitions, separated from MapLibre's native/WebGL allocations where the
   browser exposes them separately.

Build weight is deterministic enough for every change. Network, interaction and
memory use the frozen scenarios in `svelte/tests/e2e/deterministic`; they must not
be inferred from a production project that can change between runs.

## Bundle profiler

Run from `svelte/`:

```bash
npm run profile:bundle
node scripts/profile-bundle.mjs --json
```

The profiler reads SvelteKit's generated node map and Vite client manifest,
verifies that every declared node still maps to the expected route, recursively
deduplicates its static imports and compresses the emitted bytes. It includes the
application entry and ancestor layouts. It excludes other route entries that the
router can load later; feature-level dynamic imports are reported as deferred
entries.

The committed baseline is
[`baselines/frontend-bundle-94c9bb8684c0.json`](baselines/frontend-bundle-94c9bb8684c0.json).
It was built with Node 22.18.0, matching `.node-version`. Release comparisons
must still build baseline and candidate under the same pinned Node major in one
CI job; a stored report from another machine is evidence, not a relative gate.
The companion
[`baselines/frontend-phase0-94c9bb8684c0.md`](baselines/frontend-phase0-94c9bb8684c0.md)
records the pre-fixture checks, warnings and structural observations. Browser
evidence is now attached to every deterministic Playwright result as
`browser-performance.json`; its paired automated WCAG evidence is
`accessibility.json`.

## Initial budgets

The first optimization programme uses both relative and absolute gates. Relative
gates compare merge base and candidate on the same runner. Absolute budgets
prevent a succession of individually small regressions.

| Surface | Phase-0 Brotli | First absolute budget |
|---|---:|---:|
| Home | 179.7 KiB | 125 KiB |
| Project overview | 170.3 KiB | 150 KiB |
| Analysis, current implementation | 477.7 KiB | 400 KiB when map-capable |
| Analysis without a map-capable artifact | not yet separable | 180 KiB |
| Data | 165.6 KiB | 140 KiB |
| Advanced configuration | 285.1 KiB | 170 KiB before editor activation |

Until the planned lazy boundaries exist, absolute budgets are targets rather
than red gates. The regression gate begins immediately: no route may grow by
more than 5% Brotli without an explicit architecture approval and updated
evidence.

## Browser budgets

At the 75th percentile on the supported production device/network profile:

- LCP ≤ 2.5 s;
- INP ≤ 200 ms;
- CLS ≤ 0.1;
- no metric-switch main-thread task > 50 ms;
- an obsolete values request begins cancellation within 100 ms of a new choice;
- ten alternating metric switches do not produce monotonically retained heap;
- a baked metric transfers no whole-city value column.

Fixture dimensions and browser flags are part of the report. Results without the
fixture identity, commit, runtime and trial count are not comparable.

## Correctness gate

Performance never overrides analytical correctness. Result values, feature IDs,
null masks, quality flags, fixed-domain scales and published lineage must match
the frozen fixture. Data-derived breaks use the algorithm's declared tolerance.
An output that differs outside its contract does not receive a performance score.

## CI policy

- Required browser fixtures missing: **fail**, never skip.
- Unexpected skipped product test: **fail**.
- Serious or critical automated accessibility violation: **fail**.
- Bundle regression above the active budget: **fail**.
- Browser performance result without enough trials: inconclusive and **fail the
  qualification**, not necessarily the ordinary unit-test job.
- Stored reports are evidence; relative gates remeasure base and head on the same
  runner.
