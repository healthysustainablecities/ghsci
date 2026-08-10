import { SvelteURL } from 'svelte/reactivity';

// A REACTIVE stand-in for `$app/state` + `$app/navigation`, for components whose
// view state lives in the query string.
//
// Its own module because `vi.hoisted` cannot hold reactive state — a rune is
// invalid there (`state_invalid_placement`), and a module-level one is still in
// the temporal dead zone when the hoisted `vi.mock` factory runs. Importing an
// already-initialised object sidesteps both.
//
// Reactivity is the whole point. A plain object — which is what the AppTopBar
// mock uses, and adequate there because that component reads the URL once —
// would let every sort and filter assertion pass VACUOUSLY: `goto` would record
// a call, `page.url` would never change, the derived table would never re-run,
// and a component that ignored the URL entirely would still be green.
//
// `SvelteURL` rather than a `$state` field holding a plain `URL`: mutation of a
// built-in URL is invisible to Svelte, so the reactive class is what makes an
// in-place `href` assignment propagate to `url.searchParams` readers.

export const routeState = {
	url: new SvelteURL('http://localhost/admin')
};

/** Mimics the real `goto` closely enough for view state: it writes the URL the
 * component reads, so the round trip is actually exercised. */
export function gotoMock(target: URL | string): Promise<void> {
	routeState.url.href = new SvelteURL(target, routeState.url).href;
	return Promise.resolve();
}

export function resetRoute(href = 'http://localhost/admin'): void {
	routeState.url.href = href;
}
