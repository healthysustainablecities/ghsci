import createClient from 'openapi-fetch';
import type { paths } from './schema';
import { isAuthPath, loginUrl } from '$lib/nav/authPaths';

// Typed GHSCI API client (generated SDK only — see `npm run generate:api`).
//
// The OpenAPI paths already include the `/api/v1/...` prefix, and the browser
// reaches the API on the same origin — served by FastAPI itself in a built run
// (it serves this SPA), or reached through the Vite proxy in dev. So the base
// URL is the current origin — no prefix here.
export const api = createClient<paths>({ baseUrl: '' });

// The single injection point for ~95% of traffic: a global 401 sends the user
// to /login (21_MULTI_USER.md §9.3). Exclusions matter as much as the rule —
// `/auth/*` responses must NOT redirect, or the login form's own wrong-password
// 401 would bounce mid-attempt and `/me`'s anonymous-probe 401 would loop.
const AUTH_PREFIX = '/api/v1/auth/';

/** Validate `next` as an application-relative path (§9.3): reject schemes,
 *  protocol-relative `//host`, and anything that would leave the app. */
function safeNext(pathname: string, search: string): string {
	const candidate = pathname + search;
	if (!candidate.startsWith('/') || candidate.startsWith('//')) return '/';
	return candidate;
}

let redirecting = false;

api.use({
	onResponse({ response, request }) {
		if (typeof window === 'undefined') return response;
		if (response.status !== 401) return response;

		const url = new URL(request.url);
		// Auth endpoints render their own errors; never redirect on them.
		if (url.pathname.startsWith(AUTH_PREFIX)) return response;
		// Never navigate away from a pre-session page, and never twice.
		//
		// `isAuthPath`, not a bare '/login' check: /invite is mid-signup, and a
		// 401 from ANY other request — the project store resuming the previous
		// user's draft, say — used to throw the user off the invite page to the
		// sign-in form before they could create their account. They then had a
		// perfectly good invite link that appeared to "go to login", and asking
		// for a new token reproduced it exactly. These pages render their own
		// errors; nothing here should move them.
		if (redirecting || isAuthPath(window.location.pathname)) return response;

		redirecting = true;
		const next = safeNext(window.location.pathname, window.location.search);
		window.location.assign(loginUrl(next));
		return response;
	}
});
