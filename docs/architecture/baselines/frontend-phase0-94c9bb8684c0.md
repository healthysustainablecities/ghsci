# Frontend Phase 0 baseline

- Reference commit: `94c9bb8684c0aedc1cb8c332c8e58728c98f7712`
- Captured: 2026-09-02
- Bundle runtime: Node 22.18.0 (repository pin: 22)
- Application: Svelte 5.46.0, SvelteKit 2.70.2, Vite 7.3.6

This is the pre-remediation evidence for ADR 0009. It records the application as
found; a red or missing gate here is a planned Phase 1 correction, not evidence
that it already passed.

## Verification

| Check | Result |
|---|---|
| `npm run check` | pass; 0 errors, 0 warnings |
| `npm run lint` | pass |
| `npm test` | pass; 94 files, 700 tests |
| `npm run build` under Node 22.18.0 | pass |
| `npm run test:e2e` | incomplete; 1 setup passed, 24 product tests skipped |

The component test run required loopback-port permission for browser-mode
Vitest. The sandboxed attempt ran 336 server tests but produced `listen EPERM`;
the unrestricted loopback run is the recorded result.

## Build observations

- The MapLibre client chunk is 1,053.32 KiB minified / 283.36 KiB gzip.
- Vite reports a chunk above 500 KiB; the response is route/feature splitting
  and an enforced budget, not raising `chunkSizeWarningLimit`.
- Rollup reports unused imports inside TanStack Query's distributed modules and
  reports `brushX` as unused in `DistributionChart.svelte`, although the source
  uses it through the D3 brush construction. Neither warning failed the build.
- Full route measurements are stored in
  [`frontend-bundle-94c9bb8684c0.json`](frontend-bundle-94c9bb8684c0.json).

## Structural observations

- Analysis route: approximately 1,130 lines.
- Analysis route test: approximately 1,277 lines.
- Svelte source uses runes mode; no legacy `export let`, `$:` or `on:` component
  patterns were found.
- The application contains approximately 80 `$effect` sites, with the highest
  orchestration concentration in the analysis route.
- Nine domain components import bits-ui directly instead of the owned
  `components/ui` boundary.
- The analysis rail registry is static and its indicator selector is global to
  the open rail rather than scoped to a result surface.

## Missing runtime measurements

Network waterfalls, Core Web Vitals, interaction long tasks and retained heap
are deliberately not reported from an arbitrary live project. Phase 1 creates
immutable browser fixtures for each artifact state; those fixtures become the
measurement population. Until then, claiming production p75 or repeatable heap
figures would be false precision.

## Known release-gate failure

The current E2E fixture discovers a live analysed project and skips when none is
available. On this baseline, all 24 product journeys skipped. Phase 1 changes the
fixture to deterministic state seeds and makes an unexpected skip fail CI.
