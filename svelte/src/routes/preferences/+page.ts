import { redirect } from '@sveltejs/kit';
import { PREFERENCE_GROUPS } from '#lib/components/preferences/registry.js';
import type { PageLoad } from './$types';

// Preferences opens on its first section, as Settings opens on General.
export const load: PageLoad = () => {
	redirect(307, `/preferences/${PREFERENCE_GROUPS[0].id}`);
};
