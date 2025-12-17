import { getSettingsSchema } from '$lib/services/settings';
import { resolveActiveProject } from '$lib/utils/active-project';
import type { components } from '$lib/types/api';
import type { LayoutServerLoad } from './$types';

type SettingsResponse = components['schemas']['SettingsResponse'];
type BoundsResponse = components['schemas']['BoundsResponse'];

async function fetchSettings(fetchFn: typeof fetch): Promise<SettingsResponse | null> {
	try {
		const response = await fetchFn('/api/v1/settings');
		if (!response.ok) return null;
		return (await response.json()) as SettingsResponse;
	} catch {
		return null;
	}
}

async function fetchRegionBounds(fetchFn: typeof fetch, projectName: string): Promise<BoundsResponse | null> {
	try {
		const response = await fetchFn(`/api/v1/projects/${encodeURIComponent(projectName)}/region/bounds`);
		if (!response.ok) return null;
		return (await response.json()) as BoundsResponse;
	} catch {
		return null;
	}
}

export const load: LayoutServerLoad = async ({ fetch }) => {
	const [schema, activeProject, settings] = await Promise.all([
		getSettingsSchema({ silent: true }),
		resolveActiveProject(fetch),
		fetchSettings(fetch)
	]);

	const regionBounds = activeProject ? await fetchRegionBounds(fetch, activeProject) : null;

	return {
		schema,
		activeProject,
		settings,
		regionBounds
	};
};
