import { describe, expect, test } from 'vitest';

import { isAuthPath } from './authPaths';

describe('auth routes', () => {
	test('sign-in and invite render outside the shell', () => {
		expect(isAuthPath('/login')).toBe(true);
		expect(isAuthPath('/invite')).toBe(true);
		expect(isAuthPath('/invite/abc')).toBe(true);
		expect(isAuthPath('/admin')).toBe(false);
		expect(isAuthPath('/')).toBe(false);
	});

	test('the privacy notice is readable signed out', () => {
		// The request-access form links it for people with no account yet, so
		// the session gate must not send them to /login first.
		expect(isAuthPath('/privacy')).toBe(true);
		expect(isAuthPath('/privacypolicy')).toBe(false);
	});
});
