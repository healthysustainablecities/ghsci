# GHSCI web application

The GHSCI web client is a SvelteKit 3 application written for Svelte 5 runes,
with an owned shadcn-svelte UI layer, TanStack Svelte Query server state,
generated OpenAPI types, MapLibre and PMTiles.

Production uses `@sveltejs/adapter-static`: FastAPI/nginx serves the generated
SPA and its precompressed immutable assets. There is no Node production server.

## Required runtime

Use a current LTS release of Node. Bundle comparisons are valid only when baseline
and candidate use the same Node major and run on the same machine.

## Development

Start the API through the repository development workflow, then from this
directory run:

```bash
npm install
npm run dev
```

Vite listens on `127.0.0.1:5180` and proxies relative `/api` requests to
`GHSCI_API_PROXY_TARGET` or `http://127.0.0.1:8000`.

## Verification

```bash
npm run check
npm run lint
npm test
npm run build
npm run test:e2e
```

`test:e2e` is the deterministic artifact-state suite. It builds the app and
serves `build/` the way nginx does (`scripts/serve-build.mjs`), so it exercises
the artifact that ships, and it needs no API or external tile server.
`npm run test:e2e:live` exercises a running deployment and requires an analysed
project. In either tier, a skipped product journey fails qualification.

## Bundle profiling

```bash
npm run profile:bundle
```

The profiler builds the production client and reports recursive initial bytes for
the principal routes. Architecture, budgets and baseline interpretation are in
[`docs/architecture/26_FRONTEND_PERFORMANCE.md`](../docs/architecture/26_FRONTEND_PERFORMANCE.md).

## OpenAPI types

`src/lib/api/schema.d.ts` is generated from the repository's committed
`openapi.json`:

```bash
npm run generate:api
```

Do not hand-author endpoint schemas. Thin typed query and command wrappers are
the supported application boundary.

## User-facing strings

Paraglide is configured in `project.inlang/`; `messages/en.json` is the source
catalog and `#lib/paraglide` is generated output.

Any user-facing string in a file being changed should become a Paraglide message:

- use a snake-case key prefixed by surface;
- use placeholders for interpolation;
- import the generated message from `#lib/paraglide/messages.js`;
- do not translate API enum values, test IDs or internal diagnostic codes.

The single current locale is English. Do not machine-translate a second locale.

## Architecture

- [`docs/architecture/18_FRONTEND_ARCHITECTURE.md`](../docs/architecture/18_FRONTEND_ARCHITECTURE.md)
- [`docs/architecture/26_FRONTEND_PERFORMANCE.md`](../docs/architecture/26_FRONTEND_PERFORMANCE.md)
- [`ADR 0009`](../docs/adr/0009-svelte5-artifact-driven-frontend.md)
