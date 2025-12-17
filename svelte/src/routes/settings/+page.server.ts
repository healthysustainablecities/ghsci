import { getSettings } from '$lib/services/projects';
import type { PageServerLoad } from './$types';

export const load: PageServerLoad = async () => {
	// Load schema and settings in parallel
	const settings = await Promise.all([
		getSettings()
	]);

	return { settings };
};
