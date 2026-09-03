# ADR 0009: Svelte 5 artifact-driven frontend

- Status: Accepted
- Date: 2026-09-02
- Scope: `svelte/` and the frontend-facing API read models

## Context

GHSCI already uses Svelte 5, SvelteKit, TanStack Svelte Query, shadcn-svelte,
bits-ui, generated OpenAPI types, MapLibre and content-addressed analytical
artifacts. The remaining frontend risk is not framework age. It is that several
independent API resources are interpreted inside large components, while the UI
registry exposes tools before the artifacts behind those tools exist. This can
turn a failed query into an empty state, expose selectors with no valid option,
mix workflow history with artifact availability, and allocate whole-city values
for presentation that needs only a summary.

The application is deployed as a static SPA served by the existing FastAPI/nginx
stack. Adding a Node production server or another external service is outside the
operational model.

## Decision

1. **Retain the static SvelteKit SPA.** `adapter-static`, same-origin relative API
   requests, CSP hashes and precompression remain. Startup and route weight are
   controlled with lazy feature boundaries and budgets, not a new SSR server.
2. **Make published artifacts the UI contract.** A small, coherent
   `ProjectWorkspaceManifest` will expose project readiness, supported workflow
   phases/actions, and descriptors for prepared layers, map indicators, city
   indicators and reports. Detailed queries are enabled from that manifest.
3. **Publish analysis generations atomically.** A replacement computes privately
   while the last successful generation stays readable, then all related result
   surfaces switch together. A failed replacement never partially publishes.
4. **Use Svelte 5 runes through domain controllers.** `$state` owns local mutable
   state, `$derived` owns computed state and `$effect` is reserved for external
   effects. Analysis orchestration moves into focused `.svelte.ts` controllers;
   no general-purpose client state framework is added.
5. **Own one shadcn-svelte boundary.** Domain code normally consumes primitives
   from `lib/components/ui`. Direct bits-ui composition is allowed only when it
   adds a documented domain interaction that the local layer does not own.
6. **Prefer summary-first and tile-first result delivery.** Baked map metrics do
   not download whole-city value columns: they fetch a fixed 101-quantile
   distribution and paint the value already carried by the MVT. Dynamic surfaces
   prefer MVT joins or viewport values; unavoidable full columns stay typed,
   cancellable and bounded. The summary carries the exact represented feature
   count, and the UI labels its histogram as a sample rather than claiming exact
   bin counts.
7. **Treat quality evidence as a release artifact.** Deterministic artifact-state
   E2E fixtures, accessibility checks, bundle budgets, interaction traces, memory
   measurements and scientific parity checks must execute rather than skip.
8. **Use one identity and failure boundary.** Generated JSON requests and bespoke
   binary transports share the same cookie-session and 401 redirect policy.
   RFC 9457 bodies and HTTP status survive as one typed error, read retries are
   limited to one network/5xx retry, cancellation is terminal, and logout changes
   local identity only after the server confirms session invalidation.
9. **Make accessibility and locale behavior structural.** The shell owns the
   main landmark, skip navigation, document language and text direction. Shared
   formatters and collators follow the Paraglide locale. Pointer-only analytical
   controls provide keyboard interaction and an equivalent tabular description,
   and every automated WCAG A/AA finding blocks the deterministic browser suite.

## State vocabulary

Transport state and artifact state are separate. A request may be `pending`,
`success` or `error`; a successfully read artifact descriptor may be `absent`,
`available`, `updating`, `stale` or `failed`. An error is never converted into
`absent`.

The interface renders only available artifacts, permitted actions and relevant
controls. An absent artifact removes its tool. A first run shows workflow and
existing inputs. A replacement keeps the last published generation visible with
an updating mark. Unsupported workflow phases are not invented by the client.

## Consequences

- The backend gains one lightweight read model and an explicit publication
  generation; it does not gain a second web server or state service.
- The analysis page becomes a composition surface rather than the owner of
  workflow, selection, persistence and result-transition state machines.
- Some current tests that assert unavailable controls must be replaced by
  artifact-state tests.
- Locally owned UI primitives increase slightly while repeated trigger, menu,
  combobox, field and accessibility code decreases.
- Performance claims require before/after evidence on identical fixtures. A
  faster result with changed analytical values does not pass.

## Rejected alternatives

- **Add SSR through Node:** conflicts with the one-server deployment and does not
  solve artifact-state correctness.
- **Patch each empty selector:** duplicates capability logic and leaves partial
  query states contradictory.
- **Adopt another client state library:** Svelte 5 runes and TanStack Query are
  sufficient once ownership is separated.
- **Raise browser/server memory limits:** masks unbounded representations rather
  than fixing them.
- **Replace shadcn-svelte:** the owned source model is appropriate; consistency,
  not replacement, is required.

## Verification programme

Implementation proceeds in independently committed phases: baseline, fixtures,
workspace manifest, atomic generations, artifact-driven UI, Svelte controllers,
UI primitives, navigation, bundle work, result transport, identity/error
hardening, accessibility/i18n, and deployment validation. Each phase must leave
the repository buildable and remove the superseded path before it closes.
