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

const LEGACY = 'Legacy GHSCI 4.16 Default';

test('the default method is legacy GHSCI 4.16, and the reviewed one is not offered', async () => {
	const screen = await render(MethodologyEditor);
	await expect.element(screen.getByRole('radio', { name: LEGACY })).toBeChecked();
	await expect.element(screen.getByRole('radio', { name: 'GHSCI method' })).not.toBeChecked();
	expect(screen.getByRole('radio', { name: /Reviewed method/ }).query()).toBeNull();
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
		.element(screen.getByRole('radio', { name: LEGACY }))
		.toHaveAccessibleDescription(/The method of the GHSCI software \(global-indicators 4\.16\)/);
	await expect
		.element(screen.getByRole('radio', { name: 'GHSCI method' }))
		.toHaveAccessibleDescription(/Exact population counts/);
	const text = screen.container.textContent ?? '';
	for (const jargon of [
		'lattice',
		'CRS',
		'policy',
		'border_cells',
		'byte-parity',
		'quad_segs',
		'segments',
		'OSMnx',
		'networkx',
		'fold'
	]) {
		expect(text).not.toContain(jargon);
	}
});

test('the default method says it builds the street network as legacy GHSCI did', async () => {
	const screen = await render(MethodologyEditor);
	await expect
		.element(screen.getByText(/It counts your study area's population/))
		.toMatchTextContent(
			/builds the street network as legacy GHSCI did.*intersections are then counted/s
		);
	await expect
		.element(screen.getByRole('radio', { name: LEGACY }))
		.toHaveAccessibleDescription(
			/your street network and its intersections come out as legacy GHSCI computes them/
		);
});

test('the default draft is already on the grid legacy figures need, with a link', async () => {
	const screen = await render(MethodologyEditor);
	await expect
		.element(screen.getByText(/Legacy figures also need legacy GHSCI's 100 m grid/))
		.toMatchTextContent(/^Done: /);
	await expect
		.element(screen.getByRole('link', { name: 'Aggregation' }))
		.toHaveAttribute('href', '/projects/p-test/settings/aggregation');
});

test('another grid under the legacy method reads as to do', async () => {
	projectStore.config.aggregation = { method: 'canonical', active_grid_name: 'g1_mollweide_100m' };
	const screen = await render(MethodologyEditor);
	await expect
		.element(screen.getByText(/Legacy figures also need legacy GHSCI's 100 m grid/))
		.toMatchTextContent(/^To do: /);
});

test('the grid follows the method: legacy grid ⇄ Standard grid', async () => {
	projectStore.config.aggregation = { method: 'legacy_grid' };
	const screen = await render(MethodologyEditor);

	await screen.getByRole('radio', { name: 'GHSCI method' }).click();
	await vi.waitFor(() => expect(projectStore.config.methodology).toBe('legacy_v0'));
	expect(projectStore.config.aggregation).toEqual({
		method: 'canonical',
		active_grid_name: 'g1_mollweide_100m'
	});
	expect(screen.getByText(/Legacy figures also need/).query()).toBeNull();

	await screen.getByRole('radio', { name: LEGACY }).click();
	await vi.waitFor(() => expect(projectStore.config.methodology).toBe('legacy_v4_16'));
	expect(projectStore.config.aggregation).toEqual({ method: 'legacy_grid' });
});

test('leaving the legacy method keeps a grid the user chose themselves', async () => {
	projectStore.config.methodology = 'legacy_v4_16';
	projectStore.config.aggregation = { method: 'metric_regular', grid_size_m: 250 };
	const screen = await render(MethodologyEditor);
	await screen.getByRole('radio', { name: 'GHSCI method' }).click();
	await vi.waitFor(() => expect(projectStore.config.methodology).toBe('legacy_v0'));
	expect(projectStore.config.aggregation).toEqual({ method: 'metric_regular', grid_size_m: 250 });
});

test('the map projection: empty is automatic, a code is stored, anything else is refused', async () => {
	const screen = await render(MethodologyEditor);
	const field = screen.getByRole('textbox', { name: 'Map projection' });
	await expect.element(field).toHaveAttribute('placeholder', 'Automatic');

	await field.fill('5635');
	await vi.waitFor(() => expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:5635' }));
	await field.fill('epsg:32628');
	await vi.waitFor(() => expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:32628' }));

	await field.fill('UTM 28N');
	await expect.element(screen.getByText(/Enter an EPSG code such as EPSG:5635/)).toBeVisible();
	await expect.element(field).toHaveAttribute('aria-invalid', 'true');
	expect(projectStore.config.metric_crs).toEqual({ id: 'EPSG:32628' });

	await field.fill('');
	await vi.waitFor(() => expect(projectStore.config.metric_crs).toBeNull());
	expect(screen.getByText(/Enter an EPSG code/).query()).toBeNull();
});
