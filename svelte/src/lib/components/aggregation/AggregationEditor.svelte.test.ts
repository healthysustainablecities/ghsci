import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// The ceiling check posts to /regions/preview; make the response controllable
// per test. GET/PUT stubs keep hydrate/autosave off the network.
const post = vi.hoisted(() =>
	vi.fn().mockResolvedValue({
		data: { estimated_grid_cells: 20_000, grid_cell_warning: null },
		error: undefined,
		response: { status: 200 }
	})
);
vi.mock('$lib/api/client', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({ data: {}, error: undefined, response: { status: 200 } }),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: post
	}
}));

import Harness from '$lib/test/EditorQueryHarness.svelte';
import AggregationEditor from './AggregationEditor.svelte';
import { projectStore } from '$lib/stores/project.svelte';

beforeEach(() => {
	localStorage.clear();
	post.mockClear();
	projectStore.id = 'p-test';
	projectStore.config.region = { kind: 'bounds', bbox: [-15.47, 28.06, -15.33, 28.18] };
	projectStore.config.aggregation = undefined;
	projectStore.config.population = undefined;
});

function mount() {
	return render(Harness, { editor: AggregationEditor, client: new QueryClient() });
}

test('seeds the backend default: a 100 m regular metric grid', async () => {
	mount();
	await vi.waitFor(() => {
		expect(projectStore.config.aggregation?.method).toBe('metric_regular');
		expect(projectStore.config.aggregation?.grid_size_m).toBe(100);
	});
});

test('canonical receives the registered default lattice and clears the grain', async () => {
	projectStore.config.aggregation = { method: 'canonical' };
	const screen = mount();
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
	mount();
	await vi.waitFor(() => {
		expect(projectStore.config.population?.round_value).toBe(false);
		expect(projectStore.config.population?.threshold?.enabled).toBe(false);
	});
});

test('shows the neutral cell estimate when under the ceiling', async () => {
	const screen = mount();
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
	const screen = mount();
	await expect.element(screen.getByText(/city-scale ceiling/)).toBeInTheDocument();
});

test('raster_pixels makes no ceiling claim: no estimate request at all', async () => {
	projectStore.config.aggregation = { method: 'raster_pixels' };
	mount();
	// Let the debounce window and any effect flushes pass.
	await new Promise((resolve) => setTimeout(resolve, 400));
	expect(post).not.toHaveBeenCalled();
});
