// The Administration section registry. The shell renders the sidebar from this
// list; adding a section = one entry here + a route under admin/<slug>/.
//
// Same shape as `lib/settings/sections.ts` on purpose: an administrator moving
// between Settings and Administration should not have to learn a second layout.
export type AdminSection = {
	/** Empty for the index route, which IS the first section rather than a
	 *  redirect — `/admin` should show something, not bounce. */
	slug: string;
	label: string;
};

export const adminSections: AdminSection[] = [
	{ slug: '', label: 'Users' },
	{ slug: 'invitations', label: 'Invitations' },
	{ slug: 'access-requests', label: 'Access requests' }
];

export function adminHref(slug: string): string {
	return slug ? `/admin/${slug}` : '/admin';
}
