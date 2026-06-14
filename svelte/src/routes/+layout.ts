// GHSCI is a single-tenant, client-heavy internal tool: all data is fetched
// client-side (TanStack Query) and the UI is a MapLibre map + forms — there is no
// SEO or public-SSR need. Render as a client-only SPA.
//
// This is also a CORRECTNESS fix: with SSR on, the server rendered pages with the
// stores' DEFAULTS (localStorage is a client-only API, absent during SSR), and the
// module-singleton constructors' client-side localStorage reads did not reliably
// re-apply after hydration — so persisted UI state (map preferences `ghsci_map_prefs`
// and per-project layer visibility `ghsci_explore_layers`) reset to defaults on every
// reload. Rendering client-only makes those constructor reads run with no
// server-default render to fight, so the saved state drives the UI from first paint.
export const ssr = false;

// Keep client-side rendering (the default) and prerendering off — every route is
// project/runtime-scoped, nothing is static.
export const prerender = false;
