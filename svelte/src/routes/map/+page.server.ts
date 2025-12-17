import { redirect } from '@sveltejs/kit';
import { fetchResults } from '$lib/services/results.service';
import type { PageServerLoad } from './$types';
import { resolveActiveProject } from '$lib/utils/active-project';

export const load: PageServerLoad = async ({ fetch }) => {
	const activeProject = await resolveActiveProject(fetch);

	if (!activeProject) {
		throw redirect(302, '/');
	}

	const results = await Promise.all([fetchResults()]);
	return { results };
};
