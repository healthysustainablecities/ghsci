import { error } from '@sveltejs/kit';
import { PREFERENCE_GROUPS } from '#lib/components/preferences/registry.js';
import type { PageLoad } from './$types';

export const load: PageLoad = ({ params }) => {
	if (!PREFERENCE_GROUPS.some((group) => group.id === params.section)) {
		error(404, 'No such preferences section');
	}
	return { id: params.section };
};
