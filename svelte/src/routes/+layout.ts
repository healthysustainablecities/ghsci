// A client-only SPA: all data is fetched client-side and the UI is a map and forms.
//
// This is also a CORRECTNESS matter: with SSR on, the server renders the stores'
// DEFAULTS (it has no localStorage), and the browser's own values do not reliably
// re-apply after hydration, so saved map preferences reset on every reload.
export const ssr = false;
