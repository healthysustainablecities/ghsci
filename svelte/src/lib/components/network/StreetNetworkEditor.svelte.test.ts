import { render } from 'vitest-browser-svelte';
import { expect, test, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } }),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } })
	}
}));

import StreetNetworkEditor from './StreetNetworkEditor.svelte';
import { defaultStreetNetwork, projectStore } from '#lib/stores/project.svelte.js';
import { defaultSamplePoints } from '#lib/stores/project/defaults.js';

test('the map projection the graph is projected into is linked where it is set', async () => {
	projectStore.id = 'p-test';
	const screen = await render(StreetNetworkEditor);
	await expect
		.element(screen.getByRole('link', { name: 'Region' }))
		.toHaveAttribute('href', '/projects/p-test/settings/region');
});

test('sample points in open space are left out by a switch, on street samples only', async () => {
	projectStore.config.street_network = defaultStreetNetwork();
	projectStore.config.sample_points = { ...defaultSamplePoints(), exclude_open_space: true };
	const screen = await render(StreetNetworkEditor);
	await screen.getByText('Advanced settings', { exact: true }).first().click();
	const control = screen.getByRole('switch', { name: 'Leave out points in open space' });
	await expect.element(control).toBeChecked();
	await control.click();
	expect(projectStore.config.sample_points.exclude_open_space).toBe(false);

	projectStore.config.street_network.pedestrian_sample_model = 'grid';
	await expect.element(control).not.toBeInTheDocument();
});
