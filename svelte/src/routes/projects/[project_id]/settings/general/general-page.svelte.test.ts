import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({
	api: {
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: undefined, error: undefined }),
		GET: vi.fn().mockResolvedValue({ data: undefined, error: undefined, response: { status: 200 } })
	}
}));
vi.mock('#lib/api/queries.js', () => ({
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
import { projectStore } from '#lib/stores/project.svelte.js';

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
	const screen = await render(GeneralSettingsPage);
	await expect.element(screen.getByLabelText('Project name')).toBeInTheDocument();
	await expect.element(screen.getByLabelText('Country code')).toBeInTheDocument();
	// The country is named ONCE, by the control itself. It used to be repeated in
	// a helper line underneath, which said half of what the control already said.
	await expect.element(screen.getByLabelText('Country code')).toHaveTextContent('IT · Italy');
	expect(screen.getByText('Italy', { exact: true }).query()).toBeNull();
	await expect.element(screen.getByText(/codename/i)).not.toBeInTheDocument();
	await expect.element(screen.getByText('it_turin_mobility_2026_prj')).not.toBeInTheDocument();
});
