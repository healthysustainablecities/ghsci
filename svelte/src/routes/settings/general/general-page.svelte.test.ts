import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

vi.mock('$lib/api/queries', () => ({
	catalogEnumsQuery: () => ({
		data: {
			countries: [
				{ code: 'IT', name: 'Italy' },
				{ code: 'ES', name: 'Spain' }
			]
		}
	})
}));

import GeneralSettingsPage from './+page.svelte';
import { projectStore } from '$lib/stores/project.svelte';

beforeEach(() => {
	projectStore.id = 'project-1';
	projectStore.config = {
		...projectStore.config,
		name: 'Turin Mobility',
		codename: 'it_turin_mobility_2026_prj',
		target_year: 2026,
		country: { code: 'IT' }
	};
});

test('general settings does not expose the internal codename', async () => {
	const screen = render(GeneralSettingsPage);
	await expect.element(screen.getByLabelText('Project name')).toBeInTheDocument();
	await expect.element(screen.getByLabelText('Country code')).toBeInTheDocument();
	// The selected country's name is surfaced as the field's helper text.
	await expect.element(screen.getByText('Italy', { exact: true })).toBeInTheDocument();
	await expect.element(screen.getByText(/codename/i)).not.toBeInTheDocument();
	await expect.element(screen.getByText('it_turin_mobility_2026_prj')).not.toBeInTheDocument();
});
