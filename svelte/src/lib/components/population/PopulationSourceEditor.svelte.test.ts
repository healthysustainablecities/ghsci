import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Keep autosave/hydrate off the network and feed the upload-profiles query so
// FileUploadField can mount.
vi.mock('$lib/api/client', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({
			data: { population_raster: { accept: '.tif,.tiff', max_size_bytes: 1073741824 } },
			error: undefined,
			response: { status: 200 }
		}),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ error: undefined })
	}
}));

import Harness from '$lib/test/EditorQueryHarness.svelte';
import PopulationSourceEditor from './PopulationSourceEditor.svelte';
import { projectStore } from '$lib/stores/project.svelte';

beforeEach(() => {
	localStorage.clear();
	projectStore.id = 'p-test';
	// Seed default: raster_grid + GHSL auto-fetch.
	projectStore.config.sources.population = {
		loader: 'raster_grid_loader',
		preset: 'ghsl_ghs_pop_r2023a',
		params: { fetch: { provider: 'ghsl' } }
	};
	projectStore.config.population = undefined;
});

function mount() {
	return render(Harness, { editor: PopulationSourceEditor, client: new QueryClient() });
}

test('defaults to GHSL download mode', async () => {
	const screen = mount();
	await expect.element(screen.getByLabelText('Source')).toHaveValue('ghsl');
	await expect.element(screen.getByText(/GHSL GHS-POP 3 arc-second/i)).toBeInTheDocument();
});

test('a configured uploaded raster re-shows its filename after reload', async () => {
	// Mirrors a reload: only the draft survives — source_path plus the UI-only
	// provenance (original_filename/size_bytes) in params. The upload field must
	// re-show the name (and offer Replace), not the internal staged path.
	projectStore.config.sources.population = {
		loader: 'raster_grid_loader',
		preset: 'ghs_pop_2023a',
		params: {
			source_path: '/uploads/abc123.tif',
			original_filename: 'las-palmas-ghspop.tif',
			size_bytes: 4096
		}
	};
	const screen = mount();

	await expect.element(screen.getByText('las-palmas-ghspop.tif')).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: /replace/i })).toBeInTheDocument();
});

test('a source-mode switch leaves the typed population processing section untouched', async () => {
	// Grid tuning lives in the typed project_config.population section, NOT in the
	// source params — so switching upload↔download cannot wipe it (no carry-over needed).
	projectStore.config.population = {
		grid_method: 'metric_regular',
		grid_size_m: 250,
		round_value: false,
		threshold: { enabled: true, value: 5, on_missing: 'keep' }
	};
	const screen = mount();

	// Switch the source from GHSL download → upload.
	await screen.getByLabelText('Source').selectOptions('upload');

	// Processing section is untouched…
	expect(projectStore.config.population).toEqual({
		grid_method: 'metric_regular',
		grid_size_m: 250,
		round_value: false,
		threshold: { enabled: true, value: 5, on_missing: 'keep' }
	});
	// …and the source params carry NO processing keys (source identity only).
	const params = projectStore.config.sources.population.params;
	expect(params.grid_method).toBeUndefined();
	expect(params.threshold).toBeUndefined();
	expect(params.fetch).toBeUndefined(); // and the source identity did change
});

test('selecting the metric grid defaults the cell size to 100 m (loader rejects null)', async () => {
	projectStore.config.population = { grid_method: 'metric_regular' };
	mount();
	await vi.waitFor(() => {
		expect(projectStore.config.population?.grid_size_m).toBe(100);
	});
});

test('canonical grid is exposed and receives the registered default lattice', async () => {
	projectStore.config.population = { grid_method: 'canonical' };
	const screen = mount();
	await expect.element(screen.getByLabelText('Grid method')).toHaveValue('canonical');
	await vi.waitFor(() => {
		expect(projectStore.config.population?.active_grid_name).toBe('g1_mollweide_100m');
	});
	await expect.element(screen.getByText('Round to whole people')).not.toBeInTheDocument();
});
