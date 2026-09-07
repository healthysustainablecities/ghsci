import { describe, expect, test } from 'vitest';

import { adminHref, adminSections, isAdminSectionActive } from './sections';

const [users, invitations, accessRequests, system] = adminSections;

describe('which sidebar entry is current', () => {
	test('each section owns its own route', () => {
		expect(isAdminSectionActive(users, '/admin')).toBe(true);
		expect(isAdminSectionActive(invitations, '/admin/invitations')).toBe(true);
		expect(isAdminSectionActive(accessRequests, '/admin/access-requests')).toBe(true);
		expect(isAdminSectionActive(system, '/admin/system')).toBe(true);
	});

	test("a user's detail page still belongs to Users", () => {
		// Without this the sidebar highlights nothing on `/admin/users/<id>` and
		// the administrator loses their place in the shell.
		expect(isAdminSectionActive(users, '/admin/users/abc-123')).toBe(true);
	});

	test('Users does not swallow its siblings', () => {
		// The Users slug is empty, so its href is `/admin` — a bare
		// `startsWith(href)` rule would light it up on every admin page, which is
		// why the registry declares an explicit prefix instead.
		expect(isAdminSectionActive(users, '/admin/invitations')).toBe(false);
		expect(isAdminSectionActive(users, '/admin/access-requests')).toBe(false);
		expect(isAdminSectionActive(users, '/admin/system')).toBe(false);
		expect(isAdminSectionActive(invitations, '/admin')).toBe(false);
	});

	test('hrefs are unchanged', () => {
		expect(adminHref('')).toBe('/admin');
		expect(adminHref('invitations')).toBe('/admin/invitations');
		expect(adminHref('system')).toBe('/admin/system');
	});
});
