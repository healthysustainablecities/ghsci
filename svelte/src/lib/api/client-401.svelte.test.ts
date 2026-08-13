import { describe, expect, it } from 'vitest';
import { isAuthPath, loginUrl } from '$lib/nav/authPaths';

// The 401 redirect policy, stated as the two predicates the middleware uses.
// Tested here rather than through the interceptor because the interceptor
// navigates the real window, and the claim worth pinning is the DECISION.
describe('401 redirect policy (21_MULTI_USER.md §9.3)', () => {
	it('never redirects away from a pre-session page', () => {
		// The bug: the guard was `pathname.startsWith('/login')`, so a 401 from
		// ANY other request while on /invite threw the user to the sign-in form
		// mid-signup — the project store resuming the previous user's draft was
		// enough. Their invite link then "went to login", and asking for a new
		// token reproduced it exactly.
		expect(isAuthPath('/invite')).toBe(true);
		expect(isAuthPath('/login')).toBe(true);
	});

	it('does redirect from ordinary app routes', () => {
		expect(isAuthPath('/')).toBe(false);
		expect(isAuthPath('/projects/db01b6a3')).toBe(false);
		expect(isAuthPath('/settings/population')).toBe(false);
	});

	it('is not fooled by a path that merely starts with the same letters', () => {
		expect(isAuthPath('/logins-report')).toBe(false);
		expect(isAuthPath('/invitations')).toBe(false);
	});

	it('preserves where the user was going', () => {
		expect(loginUrl('/projects/db01b6a3?tab=region')).toBe(
			'/login?next=%2Fprojects%2Fdb01b6a3%3Ftab%3Dregion'
		);
	});
});
