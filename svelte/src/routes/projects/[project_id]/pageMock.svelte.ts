// A REACTIVE stand-in for `$app/state`. The other route tests mock it with a plain
// object because they read the address once; this layout's whole job is to react to
// the address CHANGING, so a plain object would make every assertion a no-op.
//
// A real URL, not `{ pathname }`: the Analysis page reads `page.url.searchParams`
// (the run panel's `?panel`, the Overview's one-shot `?autorun`), and a
// bare object makes those throw rather than fail an assertion — which reads as a
// page crash, not as a missing stub. `SvelteURL` because a plain URL is a mutable
// built-in whose parts are invisible to the reactivity graph.
import { SvelteURL } from 'svelte/reactivity';

const ORIGIN = 'http://localhost';

const url = new SvelteURL('/projects/p1', ORIGIN);
let shallow = $state.raw<{ url: URL } | null>(null);

export const page = {
	get url(): URL {
		return url;
	},
	/** The address on screen where `replaceState` changed it: `url` stays as it was. */
	get shallow(): { url: URL } | null {
		return shallow;
	},
	get params(): { project_id?: string } {
		const parts = url.pathname.split('/');
		return parts[1] === 'projects' && parts[2] ? { project_id: parts[2] } : {};
	}
};

/** Drive the mocked address — what goto() does in the real app. Callers pass a
 *  root-relative URL, with or without a query string. */
export function setUrl(next: string): void {
	url.href = next.startsWith(ORIGIN) ? next : `${ORIGIN}${next}`;
	shallow = null;
}

/** What `replaceState` does, and what Back to an entry it changed gives. */
export function setShallowUrl(next: string | URL): void {
	shallow = { url: new SvelteURL(next, ORIGIN) };
}
