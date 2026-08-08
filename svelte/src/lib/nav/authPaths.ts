// Routes that render OUTSIDE the authenticated app shell (21_MULTI_USER.md
// §9.3). The root layout consults this to decide whether to draw the top bar
// and apply the session gate — without it, /login would be gated by the very
// gate that redirects to /login (an infinite loop) and would render the app
// chrome above the sign-in form.

export const AUTH_PATHS = ['/login', '/invite'] as const;

export function isAuthPath(pathname: string): boolean {
	return AUTH_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`));
}
