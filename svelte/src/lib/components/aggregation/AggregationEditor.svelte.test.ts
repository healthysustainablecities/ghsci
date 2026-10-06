import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// The ceiling check posts to /regions/preview; make the response controllable
// per test. GET serves the grids catalog (the resolution ladder); PUT stubs
// keep autosave off the network.
const post = vi.hoisted(() =>
	vi.fn().mockResolvedValue({
		data: { estimated_grid_cells: 20_000, grid_cell_warning: null },
		error: undefined,
		response: { status: 200 }
	})
);
const GRIDS = vi.hoisted(() => ({
	items: [
		{ name: 'g1_mollweide_100m', cell_size_m: 100, crs: 'ESRI:54009' },
		{ name: 'g1_mollweide_200m', cell_size_m: 200, crs: 'ESRI:54009' },
		{ name: 'g1_mollweide_500m', cell_size_m: 500, crs: 'ESRI:54009' },
		{ name: 'g1_mollweide_1000m', cell_size_m: 1000, crs: 'ESRI:54009' }
	]
}));
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockImplementation((path: string) =>
			Promise.resolve({
				data: path === '/api/v1/catalog/grids' ? GRIDS : {},
				error: undefined,
				response: { status: 200 }
			})
		),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: post
	}
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import AggregationEditor from './AggregationEditor.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

beforeEach(() => {
	localStorage.clear();
	post.mockClear();
	projectStore.id = 'p-test';
	projectStore.config.region = { kind: 'bounds', bbox: [-15.47, 28.06, -15.33, 28.18] };
	projectStore.config.aggregation = undefined;
	projectStore.config.population = undefined;
	projectStore.config.methodology = undefined;
});

async function mount() {
	return await render(Harness, { editor: AggregationEditor, client: new QueryClient() });
}

test('seeds the backend default: the Standard grid at 100 m', async () => {
	const screen = await mount();
	await expect.element(screen.getByLabelText('Grid method')).toHaveValue('canonical');
	await vi.waitFor(() => {
		expect(projectStore.config.aggregation?.method).toBe('canonical');
		expect(projectStore.config.aggregation?.active_grid_name).toBe('g1_mollweide_100m');
		expect(projectStore.config.aggregation?.grid_size_m ?? null).toBeNull();
	});
});

test('a draft pinned to the fishnet keeps it', async () => {
	// What storage migration global/0002 writes into drafts that never chose a
	// grid: the page must show that choice, not the new default.
	projectStore.config.aggregation = { method: 'metric_regular' };
	const screen = await mount();
	await expect.element(screen.getByLabelText('Grid method')).toHaveValue('metric_regular');
	await vi.waitFor(() => expect(projectStore.config.aggregation?.grid_size_m).toBe(100));
});

test('canonical receives the registered default lattice and clears the grain', async () => {
	projectStore.config.aggregation = { method: 'canonical' };
	const screen = await mount();
	await expect.element(screen.getByLabelText('Grid method')).toHaveValue('canonical');
	await vi.waitFor(() => {
		expect(projectStore.config.aggregation?.active_grid_name).toBe('g1_mollweide_100m');
		expect(projectStore.config.aggregation?.grid_size_m ?? null).toBeNull();
	});
});

test('choosing a lattice that rejects rounding forces round_value off', async () => {
	// The loader refuses canonical + round_value at apply; the forcing rule
	// lives here (it reacts to THIS page's knob), so the invalid combo never
	// sits in the draft waiting to fail at launch.
	projectStore.config.population = {
		round_value: true,
		threshold: { enabled: true, value: 5, on_missing: 'keep' }
	};
	projectStore.config.aggregation = { method: 'canonical' };
	await mount();
	await vi.waitFor(() => {
		expect(projectStore.config.population?.round_value).toBe(false);
		expect(projectStore.config.population?.threshold?.enabled).toBe(false);
	});
});

test('shows the neutral cell estimate when under the ceiling', async () => {
	const screen = await mount();
	await expect.element(screen.getByText(/20,000 grid cells/)).toBeInTheDocument();
});

test('renders the server warning when the grain busts the ceiling', async () => {
	post.mockResolvedValue({
		data: {
			estimated_grid_cells: 280_141,
			grid_cell_warning:
				'a 100 m aggregation grid on this region would retain an estimated 280,141 cells, over the 250,000 city-scale ceiling'
		},
		error: undefined,
		response: { status: 200 }
	});
	const screen = await mount();
	await expect.element(screen.getByText(/city-scale ceiling/)).toBeInTheDocument();
});

test('raster_pixels makes no ceiling claim: no estimate request at all', async () => {
	projectStore.config.aggregation = { method: 'raster_pixels' };
	await mount();
	// Let the debounce window and any effect flushes pass.
	await new Promise((resolve) => setTimeout(resolve, 400));
	expect(post).not.toHaveBeenCalled();
});

test('the resolution ladder renders from the grids catalog and writes the lattice name', async () => {
	projectStore.config.aggregation = { method: 'canonical' };
	const screen = await mount();
	await screen.getByLabelText('Resolution').selectOptions('g1_mollweide_500m');
	expect(projectStore.config.aggregation?.active_grid_name).toBe('g1_mollweide_500m');
	// The ceiling estimate follows the selected grain, not a hardcoded 100.
	await vi.waitFor(() => {
		const grains = post.mock.calls.map((c) => c[1]?.body?.grid_size_m);
		expect(grains).toContain(500);
	});
});

test('the legacy raster_pixels option is hidden unless methodology is legacy_v0', async () => {
	const screen = await mount();
	await expect.element(screen.getByLabelText('Grid method')).toBeInTheDocument();
	expect(screen.container.querySelector('option[value="raster_pixels"]')).toBeNull();
});

test('legacy_v0 methodology exposes the raster_pixels option', async () => {
	projectStore.config.methodology = 'legacy_v0';
	const screen = await mount();
	await vi.waitFor(() => {
		expect(screen.container.querySelector('option[value="raster_pixels"]')).not.toBeNull();
	});
});

test('a parity draft already on raster_pixels keeps its option under v1', async () => {
	// A select whose value is missing from its options renders blank — the
	// gate must never hide the option out from under the stored draft.
	projectStore.config.methodology = 'v1';
	projectStore.config.aggregation = { method: 'raster_pixels' };
	const screen = await mount();
	await expect.element(screen.getByLabelText('Grid method')).toHaveValue('raster_pixels');
});

test('switching the grid method removes the other variants keys instead of nulling them', async () => {
	// The draft is saved verbatim and the backend union is strict: a leftover
	// `active_grid_name: null` on a fishnet is "Extra inputs are not permitted".
	projectStore.config.aggregation = { method: 'canonical', active_grid_name: 'g1_mollweide_100m' };
	const screen = await mount();
	await screen.getByLabelText('Grid method').selectOptions('metric_regular');
	await vi.waitFor(() => {
		expect(projectStore.config.aggregation?.method).toBe('metric_regular');
		expect(projectStore.config.aggregation?.grid_size_m).toBe(100);
	});
	expect(Object.keys(projectStore.config.aggregation ?? {})).not.toContain('active_grid_name');

	await screen.getByLabelText('Grid method').selectOptions('canonical');
	await vi.waitFor(() => {
		expect(projectStore.config.aggregation?.active_grid_name).toBe('g1_mollweide_100m');
	});
	const keys = Object.keys(projectStore.config.aggregation ?? {});
	expect(keys).not.toContain('grid_size_m');
	expect(keys).not.toContain('grid_crs');
	expect(Object.values(projectStore.config.aggregation ?? {})).not.toContain(null);
});
