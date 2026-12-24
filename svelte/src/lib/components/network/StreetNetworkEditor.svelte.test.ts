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

// The server's model takes a positive whole number or nothing
// (`StreetNetworkConfig.connection_threshold: PositiveInt | None`) and a positive
// spacing (`SamplePointsConfig.interval_m: PositiveFloat`); anything else in the
// draft makes the run refuse to start.
test('a number the server refuses is not written to the draft', async () => {
	projectStore.config.street_network = defaultStreetNetwork();
	projectStore.config.sample_points = defaultSamplePoints();
	const screen = await render(StreetNetworkEditor);
	const threshold = screen.getByLabelText('Connection threshold (nodes)');
	for (const refused of ['0', '-3', '2.5']) {
		await threshold.fill(refused);
		expect(projectStore.config.street_network.connection_threshold, refused).toBeNull();
	}
	await threshold.fill('3');
	expect(projectStore.config.street_network.connection_threshold).toBe(3);
	await threshold.fill('');
	expect(projectStore.config.street_network.connection_threshold).toBeNull();

	await screen.getByText('Advanced settings', { exact: true }).first().click();
	const spacing = screen.getByLabelText('Point spacing (m)');
	const before = projectStore.config.sample_points.interval_m;
	for (const refused of ['0', '-5']) {
		await spacing.fill(refused);
		expect(projectStore.config.sample_points.interval_m, refused).toBe(before);
	}

	// Leaving a field puts back the number the draft holds: what is shown is what is saved.
	(spacing.element() as HTMLInputElement).dispatchEvent(new FocusEvent('blur'));
	await expect.element(spacing).toHaveValue(before);
	await threshold.fill('7');
	await threshold.fill('2.5');
	(threshold.element() as HTMLInputElement).dispatchEvent(new FocusEvent('blur'));
	await expect.element(threshold).toHaveValue(7);
});
