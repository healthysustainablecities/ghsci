// Routes that render OUTSIDE the authenticated app shell (21_MULTI_USER.md
// §9.3). The root layout consults this to decide whether to draw the top bar
// and apply the session gate — without it, /login would be gated by the very
// gate that redirects to /login (an infinite loop) and would render the app
// chrome above the sign-in form. The accessibility statement is here too: it
// must be readable by someone who cannot sign in. So is /privacy, for the
// reason it is public on the server: the request-access form links it for
// people who have no account to sign in with. And /signup (its /confirm page):
// the confirmation link's token rides in the URL fragment, which a redirect to
// /login would drop. /reset-password, for both reasons.

const AUTH_PATHS = [
	'/login',
	'/invite',
	'/signup',
	'/reset-password',
	'/accessibility',
	'/privacy'
] as const;

export function isAuthPath(pathname: string): boolean {
	return AUTH_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`));
}

// The sign-in URL, built in one place. Two callers reach it by different
// mechanisms — the API client's 401 middleware uses `window.location` because
// it runs outside the router, the root layout uses `goto` — but the URL
// CONTRACT is one thing, and renaming `next` in only one of them would send a
// user back to `/` after signing in with no clue why.
export function loginUrl(next: string): string {
	return `/login?next=${encodeURIComponent(next)}`;
}
