import { describe, expect, test } from 'vitest';

import { isAuthPath, isOnboardingSuppressed } from './authPaths';

describe('auth routes', () => {
	test('sign-in and invite render outside the shell', () => {
		expect(isAuthPath('/login')).toBe(true);
		expect(isAuthPath('/invite')).toBe(true);
		expect(isAuthPath('/invite/abc')).toBe(true);
		expect(isAuthPath('/admin')).toBe(false);
		expect(isAuthPath('/')).toBe(false);
	});
});

describe('where first-run onboarding is suppressed', () => {
	test('never on the administration surface', () => {
		// Everything the welcome dialog offers — create a project, open the
		// example, continue setup — is about doing analysis. An administrator
		// managing accounts is doing a different job, and interrupting it with
		// this one is what put the dialog on every /admin reload.
		expect(isOnboardingSuppressed('/admin')).toBe(true);
		expect(isOnboardingSuppressed('/admin/invitations')).toBe(true);
		expect(isOnboardingSuppressed('/admin/users/abc-123')).toBe(true);
	});

	test('never on the routes that render outside the shell', () => {
		expect(isOnboardingSuppressed('/login')).toBe(true);
		expect(isOnboardingSuppressed('/invite')).toBe(true);
	});

	test('still offered where there is something to onboard', () => {
		expect(isOnboardingSuppressed('/')).toBe(false);
		expect(isOnboardingSuppressed('/projects/abc/analysis')).toBe(false);
		// Not a prefix accident: a project whose name merely starts with "admin"
		// is still a project.
		expect(isOnboardingSuppressed('/administrivia')).toBe(false);
	});
});
