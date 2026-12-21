import { describe, expect, test } from 'vitest';

import { isAuthPath } from './authPaths';

describe('auth routes', () => {
	// The 401 redirect also consults this. Its guard was once
	// `startsWith('/login')`, so a 401 while on /invite threw the user to the
	// sign-in form mid-signup, and a new invite link reproduced it exactly.
	test.each(['/login', '/login/', '/invite', '/invite/abc', '/accessibility'])(
		'%s is outside the shell',
		(path) => {
			expect(isAuthPath(path)).toBe(true);
		}
	);

	// The last three guard against a prefix match letting a real route escape the gate.
	test.each([
		'/',
		'/admin',
		'/projects/db01b6a3',
		'/settings/population',
		'/loginsomething',
		'/logins-report',
		'/invitations'
	])('%s is an app route', (path) => {
		expect(isAuthPath(path)).toBe(false);
	});

	test('the privacy notice is readable signed out', () => {
		// The request-access form links it for people with no account yet, so
		// the session gate must not send them to /login first.
		expect(isAuthPath('/privacy')).toBe(true);
		expect(isAuthPath('/privacypolicy')).toBe(false);
	});

	test('the sign-up confirmation is reachable signed out', () => {
		// Its token rides in the fragment: a redirect to /login would lose it.
		expect(isAuthPath('/signup/confirm')).toBe(true);
		expect(isAuthPath('/signups')).toBe(false);
	});

	test('the password reset is reachable signed out', () => {
		expect(isAuthPath('/reset-password')).toBe(true);
	});
});
