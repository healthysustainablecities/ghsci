import { render } from 'vitest-browser-svelte';
import { userEvent } from 'vitest/browser';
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
	await expect.element(screen.getByRole('radio', { name: 'Standard grid' })).toBeChecked();
	await vi.waitFor(() => {
		expect(projectStore.config.aggregation?.method).toBe('canonical');
		expect(projectStore.config.aggregation?.active_grid_name).toBe('g1_mollweide_100m');
		expect(projectStore.config.aggregation?.grid_size_m ?? null).toBeNull();
	});
});

test('a draft pinned to the custom grid keeps it', async () => {
	// What storage migration global/0002 writes into drafts that never chose a
	// grid: the page must show that choice, not the new default.
	projectStore.config.aggregation = { method: 'metric_regular' };
	const screen = await mount();
	await expect.element(screen.getByRole('radio', { name: 'Custom grid' })).toBeChecked();
	await vi.waitFor(() => expect(projectStore.config.aggregation?.grid_size_m).toBe(100));
});

test('canonical receives the registered default lattice and clears the grain', async () => {
	projectStore.config.aggregation = { method: 'canonical' };
	const screen = await mount();
	await expect.element(screen.getByRole('radio', { name: 'Standard grid' })).toBeChecked();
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
	await expect
		.element(screen.getByText('Your region has about 20,000 cells at this cell size.'))
		.toBeInTheDocument();
});

test('renders the server warning when the grain busts the ceiling', async () => {
	post.mockResolvedValue({
		data: {
			estimated_grid_cells: 612_000,
			grid_cell_warning:
				'At 100 m, this region would have about 612,000 cells. The limit is 500,000, so the run would be refused. Choose larger cells or a smaller region.'
		},
		error: undefined,
		response: { status: 200 }
	});
	const screen = await mount();
	await expect
		.element(screen.getByText('This grid is too fine for your region'))
		.toBeInTheDocument();
	await expect.element(screen.getByText(/The limit is 500,000/)).toBeInTheDocument();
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
	await screen.getByLabelText('Cell size').selectOptions('g1_mollweide_500m');
	expect(projectStore.config.aggregation?.active_grid_name).toBe('g1_mollweide_500m');
	// The ceiling estimate follows the selected grain, not a hardcoded 100.
	await vi.waitFor(() => {
		const grains = post.mock.calls.map((c) => c[1]?.body?.grid_size_m);
		expect(grains).toContain(500);
	});
});

test('the legacy raster_pixels option is hidden unless methodology is legacy_v0', async () => {
	const screen = await mount();
	await expect.element(screen.getByRole('radio', { name: 'Standard grid' })).toBeInTheDocument();
	expect(screen.getByRole('radio', { name: 'Raster pixels' }).query()).toBeNull();
});

test('legacy_v0 methodology exposes the raster_pixels option', async () => {
	projectStore.config.methodology = 'legacy_v0';
	const screen = await mount();
	await expect.element(screen.getByRole('radio', { name: 'Raster pixels' })).toBeInTheDocument();
});

test('a parity draft already on raster_pixels keeps its option under v1', async () => {
	// The group would show nothing selected if the stored choice were missing from
	// it: the gate must never hide the option out from under the stored draft.
	projectStore.config.methodology = 'v1';
	projectStore.config.aggregation = { method: 'raster_pixels' };
	const screen = await mount();
	await expect.element(screen.getByRole('radio', { name: 'Raster pixels' })).toBeChecked();
});

test('switching the grid method removes the other variants keys instead of nulling them', async () => {
	// The draft is saved verbatim and the backend union is strict: a leftover
	// `active_grid_name: null` on a custom grid is "Extra inputs are not permitted".
	projectStore.config.aggregation = { method: 'canonical', active_grid_name: 'g1_mollweide_100m' };
	const screen = await mount();
	await screen.getByRole('radio', { name: 'Custom grid' }).click();
	await vi.waitFor(() => {
		expect(projectStore.config.aggregation?.method).toBe('metric_regular');
		expect(projectStore.config.aggregation?.grid_size_m).toBe(100);
	});
	expect(Object.keys(projectStore.config.aggregation ?? {})).not.toContain('active_grid_name');

	await screen.getByRole('radio', { name: 'Standard grid' }).click();
	await vi.waitFor(() => {
		expect(projectStore.config.aggregation?.active_grid_name).toBe('g1_mollweide_100m');
	});
	const keys = Object.keys(projectStore.config.aggregation ?? {});
	expect(keys).not.toContain('grid_size_m');
	expect(keys).not.toContain('grid_crs');
	expect(Object.values(projectStore.config.aggregation ?? {})).not.toContain(null);
});

// ---- the wording ------------------------------------------------------------

test('each choice explains itself in plain words, and says nothing constant about the others', async () => {
	// The help used to be ONE paragraph naming all three methods whichever was
	// selected, in terms (versioned global lattice, metric CRS, byte-parity) nobody
	// outside the project could read. Now a choice carries its own description.
	const screen = await mount();

	await expect
		.element(screen.getByRole('radio', { name: 'Standard grid' }))
		.toHaveAccessibleDescription(/one shared grid for the whole world.*comparing cities and years/);
	await expect
		.element(screen.getByRole('radio', { name: 'Custom grid' }))
		.toHaveAccessibleDescription(/size you choose.*not GHS-POP.*specific to this project/);
	// Legacy is not offered, so it is not described either.
	expect(screen.getByText(/reproducing legacy GHSCI results/).query()).toBeNull();

	const text = screen.container.textContent ?? '';
	for (const jargon of ['lattice', 'CRS', 'byte-parity', 'mass-conserving', 'fishnet']) {
		expect(text).not.toContain(jargon);
	}
});

test('the recommended and advanced choices are labelled as such', async () => {
	const screen = await mount();
	await expect
		.element(screen.getByRole('radio', { name: 'Standard grid Recommended' }))
		.toBeInTheDocument();
	await expect
		.element(screen.getByRole('radio', { name: 'Custom grid Advanced' }))
		.toBeInTheDocument();
});

test('the legacy choice says what it is for', async () => {
	projectStore.config.methodology = 'legacy_v0';
	const screen = await mount();
	await expect
		.element(screen.getByRole('radio', { name: 'Raster pixels Legacy' }))
		.toHaveAccessibleDescription(/Only for reproducing legacy GHSCI results/);
});

test('only the selected grid shows its own settings', async () => {
	const screen = await mount();
	// Standard grid: a cell-size list, no free-text size.
	await expect.element(screen.getByLabelText('Cell size')).toBeInTheDocument();
	expect(screen.getByLabelText('Cell size (metres)').query()).toBeNull();

	await screen.getByRole('radio', { name: 'Custom grid' }).click();
	await expect.element(screen.getByLabelText('Cell size (metres)')).toHaveValue(100);
	expect(screen.getByLabelText('Cell size', { exact: true }).query()).toBeNull();

	projectStore.config.methodology = 'legacy_v0';
	await screen.getByRole('radio', { name: 'Raster pixels' }).click();
	await expect
		.element(screen.getByRole('switch', { name: "Legacy GHSCI's 100 m grid" }))
		.toBeInTheDocument();
	expect(screen.getByLabelText('Cell size (metres)').query()).toBeNull();
});

// ---- legacy GHSCI's grid (raster pixels) -----------------------------------

test('the legacy 100 m grid switch stores resample_m and removes it when off', async () => {
	projectStore.config.methodology = 'legacy_v4_16';
	projectStore.config.aggregation = { method: 'raster_pixels' };
	const screen = await mount();
	const legacyGrid = screen.getByRole('switch', { name: "Legacy GHSCI's 100 m grid" });
	await expect.element(legacyGrid).not.toBeChecked();
	await expect
		.element(legacyGrid)
		.toHaveAccessibleDescription(/redraws them as 100 m squares.*reproduce its population figures/);

	await legacyGrid.click();
	await vi.waitFor(() => expect(projectStore.config.aggregation?.resample_m).toBe(100));

	await legacyGrid.click();
	await vi.waitFor(() =>
		expect(Object.keys(projectStore.config.aggregation ?? {})).not.toContain('resample_m')
	);
});

test('leaving raster pixels removes the legacy grid setting', async () => {
	// Only raster pixels accepts it: the backend union is strict, so a leftover
	// resample_m on the Standard grid would make the project unrunnable.
	projectStore.config.aggregation = { method: 'raster_pixels', resample_m: 100 };
	const screen = await mount();
	await screen.getByRole('radio', { name: 'Standard grid' }).click();
	await vi.waitFor(() => expect(projectStore.config.aggregation?.method).toBe('canonical'));
	expect(Object.keys(projectStore.config.aggregation ?? {})).not.toContain('resample_m');
});

test('the legacy GHSCI 4.16 method offers raster pixels too', async () => {
	projectStore.config.methodology = 'legacy_v4_16';
	const screen = await mount();
	await expect.element(screen.getByRole('radio', { name: 'Raster pixels' })).toBeInTheDocument();
});

test('the arrow keys move between the choices', async () => {
	const screen = await mount();
	(screen.getByRole('radio', { name: 'Standard grid' }).element() as HTMLElement).focus();
	await userEvent.keyboard('{ArrowDown}');
	await expect.element(screen.getByRole('radio', { name: 'Custom grid' })).toBeChecked();
	expect(projectStore.config.aggregation?.method).toBe('metric_regular');
});

test('a cell size that cannot work is said so, never stored, and the field goes back on leaving', async () => {
	projectStore.config.aggregation = { method: 'metric_regular', grid_size_m: 250 };
	const screen = await mount();
	const input = screen.getByLabelText('Cell size (metres)');

	await userEvent.fill(input.element(), '0');
	await expect.element(screen.getByText('Enter a cell size above 0 metres.')).toBeInTheDocument();
	await expect.element(input).toHaveAttribute('aria-invalid', 'true');
	expect(projectStore.config.aggregation?.grid_size_m).toBe(250);

	await userEvent.tab(); // leaving the field restores the last good size
	await expect.element(input).toHaveValue(250);
	expect(screen.getByText('Enter a cell size above 0 metres.').query()).toBeNull();

	// A real size is stored as it is typed, with no complaint.
	await userEvent.fill(input.element(), '300');
	await vi.waitFor(() => expect(projectStore.config.aggregation?.grid_size_m).toBe(300));
	expect(screen.getByText('Enter a cell size above 0 metres.').query()).toBeNull();
});

test('an emptied cell size is mid-edit, not an error', async () => {
	projectStore.config.aggregation = { method: 'metric_regular', grid_size_m: 250 };
	const screen = await mount();
	const input = screen.getByLabelText('Cell size (metres)');

	await userEvent.clear(input.element());

	expect(screen.getByText('Enter a cell size above 0 metres.').query()).toBeNull();
	expect(projectStore.config.aggregation?.grid_size_m).toBe(250);
});
