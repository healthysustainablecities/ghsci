import createClient from 'openapi-fetch';
import { getLocale } from '#lib/paraglide/runtime.js';
import type { paths } from './schema';
import { isAuthPath, loginUrl } from '#lib/nav/authPaths.js';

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

/** Pure policy boundary, exported so every transport can share one tested
 *  decision without needing to simulate browser navigation. */
export function unauthorizedRedirectUrl(
	status: number,
	requestPathname: string,
	currentPathname: string,
	currentSearch: string,
	alreadyRedirecting = false
): string | null {
	if (status !== 401 || requestPathname.startsWith(AUTH_PREFIX)) return null;
	if (alreadyRedirecting || isAuthPath(currentPathname)) return null;
	return loginUrl(safeNext(currentPathname, currentSearch));
}

/** Apply the 401 policy to a response's status. Exported for the requests this
 *  client does not make: MapLibre's worker fetches a GeoJSON layer or a tile from
 *  its URL, and a refused session must send the reader to sign in from there too. */
export function applyAuthStatus(status: number, requestUrl: string | URL): void {
	if (typeof window === 'undefined') return;
	const requestPathname = new URL(String(requestUrl), window.location.origin).pathname;
	const destination = unauthorizedRedirectUrl(
		status,
		requestPathname,
		window.location.pathname,
		window.location.search,
		redirecting
	);
	if (destination) {
		redirecting = true;
		window.location.assign(destination);
	}
}

function applyAuthPolicy(response: Response, requestUrl: string | URL): Response {
	applyAuthStatus(response.status, requestUrl);
	return response;
}

// Every request says which language the app is in, so the server answers in it
// (indicator names, errors) and can pick documents' language.
api.use({
	onRequest({ request }) {
		request.headers.set('Accept-Language', getLocale());
		return request;
	},
	onResponse({ response, request }) {
		return applyAuthPolicy(response, request.url);
	}
});

/** Same-origin transport for payloads that openapi-fetch cannot represent
 *  (currently framed binary indicator columns). Session cookies still ride on
 *  native fetch; this wrapper gives those requests the exact same 401 policy. */
export async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
	const headers = new Headers(init?.headers);
	headers.set('Accept-Language', getLocale());
	const response = await fetch(input, { ...init, headers });
	const requestUrl = input instanceof Request ? input.url : input;
	return applyAuthPolicy(response, requestUrl);
}
