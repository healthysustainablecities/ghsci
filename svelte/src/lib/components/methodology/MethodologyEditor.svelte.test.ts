import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';

vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } }),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } })
	}
}));

import MethodologyEditor from './MethodologyEditor.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

beforeEach(() => {
	localStorage.clear();
	projectStore.id = 'p-test';
	projectStore.config.methodology = undefined;
	projectStore.config.aggregation = undefined;
	projectStore.config.population = undefined;
	projectStore.config.metric_crs = null;
});

test('the default method is selected and the reviewed one is not offered', async () => {
	const screen = await render(MethodologyEditor);
	await expect.element(screen.getByRole('radio', { name: 'GHSCI method Default' })).toBeChecked();
	await expect
		.element(screen.getByRole('radio', { name: 'Legacy GHSCI 4.16 Legacy' }))
		.not.toBeChecked();
	expect(screen.getByRole('radio', { name: /Reviewed method/ }).query()).toBeNull();
	expect(screen.getByText('To match legacy figures, also:').query()).toBeNull();
});

test('a project already on the reviewed method keeps its choice visible', async () => {
	projectStore.config.methodology = 'v1';
	const screen = await render(MethodologyEditor);
	await expect
		.element(screen.getByRole('radio', { name: 'Reviewed method Preview' }))
		.toBeChecked();
});

test('each method says what it is for, in plain words', async () => {
	const screen = await render(MethodologyEditor);
	await expect
		.element(screen.getByRole('radio', { name: 'Legacy GHSCI 4.16 Legacy' }))
		.toHaveAccessibleDescription(
			/earlier GHSCI software \(global-indicators 4\.16\)\. Use it only to compare/
		);
	const text = screen.container.textContent ?? '';
	for (const jargon of ['lattice', 'CRS', 'policy', 'border_cells', 'byte-parity']) {
		expect(text).not.toContain(jargon);
	}
});

test('choosing legacy GHSCI 4.16 sets the method and lists what legacy figures also need', async () => {
	const screen = await render(MethodologyEditor);
	await screen.getByRole('radio', { name: 'Legacy GHSCI 4.16 Legacy' }).click();
	await vi.waitFor(() => expect(projectStore.config.methodology).toBe('legacy_v4_16'));

	const steps = screen.getByRole('list', { name: 'To match legacy figures, also:' });
	await expect.element(steps).toBeInTheDocument();
	const items = steps.getByRole('listitem');
	await expect.element(items.nth(0)).toMatchTextContent(/To do: Use legacy GHSCI's 100 m grid/);
	await expect
		.element(items.nth(1))
		.toMatchTextContent(/To do: Round the population to whole people/);
	await expect.element(items.nth(2)).toMatchTextContent(/To do: Use the legacy study/);
	await expect
		.element(steps.getByRole('link', { name: 'Aggregation' }))
		.toHaveAttribute('href', '/projects/p-test/settings/aggregation');

	// What the version already does is written for someone comparing figures: no code names.
	await expect
		.element(screen.getByText(/So far it counts/))
		.toMatchTextContent(/with the corner shape legacy GHSCI used/);
	const text = screen.container.textContent ?? '';
	for (const jargon of ['quad_segs', 'PostGIS', 'ST_Buffer', 'segments', 'border_cells']) {
		expect(text).not.toContain(jargon);
	}
});

test('the steps already done read as done', async () => {
	projectStore.config.methodology = 'legacy_v4_16';
	projectStore.config.aggregation = { method: 'raster_pixels', resample_m: 100 };
	projectStore.config.population = { round_value: true };
	projectStore.config.metric_crs = { id: 'EPSG:5635' };
	const screen = await render(MethodologyEditor);
	const items = screen
		.getByRole('list', { name: 'To match legacy figures, also:' })
		.getByRole('listitem');
	await expect.element(items.nth(0)).toMatchTextContent(/Done: Use legacy GHSCI's 100 m grid/);
	await expect.element(items.nth(1)).toMatchTextContent(/Done: Round the population/);
	await expect
		.element(items.nth(2))
		.toMatchTextContent(/Done: Use the legacy study's map projection/);
});
