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
});
