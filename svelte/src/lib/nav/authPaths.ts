// Routes that render OUTSIDE the authenticated app shell (21_MULTI_USER.md
// §9.3). The root layout consults this to decide whether to draw the top bar
// and apply the session gate — without it, /login would be gated by the very
// gate that redirects to /login (an infinite loop) and would render the app
// chrome above the sign-in form.

export const AUTH_PATHS = ['/login', '/invite'] as const;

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

// Routes where the first-run onboarding surfaces must not appear. They all
// offer the same thing — create a project, open the example, continue setup —
// and that is the wrong job to interrupt someone with while they are
// administering accounts.
//
// Separate from AUTH_PATHS: those render outside the app shell entirely, while
// /admin is inside it and simply has nothing to onboard.
const NO_ONBOARDING_PATHS = ['/admin'] as const;

export function isOnboardingSuppressed(pathname: string): boolean {
	if (isAuthPath(pathname)) return true;
	return NO_ONBOARDING_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`));
}
