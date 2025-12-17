import { redirect } from '@sveltejs/kit';
import type { PageLoad } from './$types';
import { resolveActiveProject } from '$lib/utils/active-project';

export const load: PageLoad = async ({ fetch }) => {
	const activeProject = await resolveActiveProject(fetch);

	if (!activeProject) {
		throw redirect(302, '/');
	}

	return { activeProject };
};
