import { describe, expect, it } from 'vitest';
import { loginUrl } from '#lib/nav/authPaths.js';
import { unauthorizedRedirectUrl } from './client';

// The 401 redirect policy, stated as the decision the middleware takes. Which
// routes are pre-session is authPaths.test.ts's.
// Tested here rather than through the interceptor because the interceptor
// navigates the real window, and the claim worth pinning is the DECISION.
describe('401 redirect policy (21_MULTI_USER.md §9.3)', () => {
	it('preserves where the user was going', () => {
		expect(loginUrl('/projects/db01b6a3?tab=region')).toBe(
			'/login?next=%2Fprojects%2Fdb01b6a3%3Ftab%3Dregion'
		);
	});

	it('applies one policy to generated and bespoke transports', () => {
		expect(
			unauthorizedRedirectUrl(
				401,
				'/api/v1/projects/p/results',
				'/projects/p/analysis',
				'?metric=walkability'
			)
		).toBe('/login?next=%2Fprojects%2Fp%2Fanalysis%3Fmetric%3Dwalkability');
		expect(unauthorizedRedirectUrl(401, '/api/v1/auth/me', '/projects/p/analysis', '')).toBeNull();
		expect(
			unauthorizedRedirectUrl(401, '/api/v1/projects/p/results', '/invite', '?token=secret')
		).toBeNull();
		expect(
			unauthorizedRedirectUrl(401, '/api/v1/projects/p/results', '/projects/p', '', true)
		).toBeNull();
		expect(
			unauthorizedRedirectUrl(403, '/api/v1/projects/p/results', '/projects/p', '')
		).toBeNull();
	});
});
