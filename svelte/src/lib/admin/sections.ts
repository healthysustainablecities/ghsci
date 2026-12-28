import * as m from '#lib/paraglide/messages.js';

// The Administration section registry. The shell renders the sidebar from this
// list; adding a section = one entry here + a route under admin/<slug>/.
//
// Same shape as `lib/settings/sections.ts` on purpose: an administrator moving
// between Settings and Administration should not have to learn a second layout.
type AdminSection = {
	/** Empty for the index route, which IS the first section rather than a
	 *  redirect — `/admin` should show something, not bounce. */
	slug: string;
	label: () => string;
	/** Pages that belong to this section but live at another path — a user's
	 *  detail page under `/admin/users/<id>` is still the Users section.
	 *
	 *  Needed because the Users slug is empty, so its href is `/admin` and a
	 *  plain prefix rule would also match `/admin/invitations`. The registry
	 *  owns section identity; the layout must not hardcode a path. */
	activePrefix?: string;
};

export const adminSections: AdminSection[] = [
	{ slug: '', label: m.admin_users, activePrefix: '/admin/users' },
	{ slug: 'invitations', label: m.admin_invitations },
	{ slug: 'access-requests', label: m.admin_access_requests },
	{ slug: 'system', label: m.admin_system }
];

export function adminHref(slug: string): string {
	return slug ? `/admin/${slug}` : '/admin';
}

/** Whether `pathname` is inside `section`. Exact match on the section's own
 *  href, plus its declared prefix — never a bare `startsWith(href)`, which
 *  would light up Users for every admin page. */
export function isAdminSectionActive(section: AdminSection, pathname: string): boolean {
	if (pathname === adminHref(section.slug)) return true;
	return section.activePrefix !== undefined && pathname.startsWith(section.activePrefix);
}
