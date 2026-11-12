import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Keep autosave/hydrate off the network and feed the upload-profiles query so
// FileUploadField can mount.
vi.mock('#lib/api/client.js', () => ({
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

import Harness from '#lib/test/EditorQueryHarness.svelte';
import PopulationSourceEditor from './PopulationSourceEditor.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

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
	projectStore.config.aggregation = undefined;
});

async function mount() {
	return await render(Harness, { editor: PopulationSourceEditor, client: new QueryClient() });
}

test('defaults to GHSL download mode', async () => {
	const screen = await mount();
	await expect.element(screen.getByLabelText('Source')).toHaveValue('ghsl');
	await expect.element(screen.getByText(/Worldwide coverage/)).toBeInTheDocument();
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
	const screen = await mount();

	await expect.element(screen.getByText('las-palmas-ghspop.tif')).toBeInTheDocument();
	await expect.element(screen.getByRole('button', { name: /replace/i })).toBeInTheDocument();
});

test('a stored file alongside a ghsl fetch shows upload mode, as the backend reads it', async () => {
	projectStore.config.sources.population = {
		loader: 'raster_grid_loader',
		preset: 'ghsl_ghs_pop_r2023a',
		params: { source_path: '/uploads/abc123.tif', fetch: { provider: 'ghsl' } }
	};
	const screen = await mount();
	await expect.element(screen.getByLabelText('Source')).toHaveValue('upload');
});

test('a source-mode switch leaves the typed population value section untouched', async () => {
	// Value knobs live in the typed project_config.population section, NOT in the
	// source params — so switching upload↔download cannot wipe them (no carry-over needed).
	projectStore.config.population = {
		round_value: false,
		threshold: { enabled: true, value: 5, on_missing: 'keep' }
	};
	const screen = await mount();

	// Switch the source from GHSL download → upload.
	await screen.getByLabelText('Source').selectOptions('upload');

	// Value section is untouched…
	expect(projectStore.config.population).toEqual({
		round_value: false,
		threshold: { enabled: true, value: 5, on_missing: 'keep' }
	});
	// …and the source params carry NO processing keys (source identity only).
	const params = projectStore.config.sources.population.params;
	expect(params.grid_method).toBeUndefined();
	expect(params.threshold).toBeUndefined();
	expect(params.fetch).toBeUndefined(); // and the source identity did change
});

test('the rounding switch appears only under the raster_pixels lattice', async () => {
	// The lattice lives on the Aggregation page; this editor only reads its
	// method to gate the value knobs that depend on it.
	projectStore.config.aggregation = { method: 'raster_pixels' };
	const screen = await mount();
	await expect.element(screen.getByText('Round to whole people')).toBeInTheDocument();
});

test('the fishnet keeps the Advanced disclosure with the display threshold', async () => {
	projectStore.config.aggregation = { method: 'metric_regular', grid_size_m: 100 };
	const screen = await mount();
	await expect.element(screen.getByText('Advanced settings')).toBeInTheDocument();
	await expect.element(screen.getByText('Hide sparsely-populated cells')).toBeInTheDocument();
});

test('an unset lattice is the default canonical grid: no advanced settings', async () => {
	// A draft that never chose a grid runs on the backend default, the canonical
	// grid (ADR 0021), which takes neither rounding nor the map display filter.
	const screen = await mount();
	await expect.element(screen.getByLabelText('Source')).toHaveValue('ghsl');
	await expect.element(screen.getByText('Advanced settings')).not.toBeInTheDocument();
	expect(screen.getByText('Round to whole people').query()).toBeNull();
});

test("legacy GHSCI's grid has the map filter, and no rounding switch", async () => {
	// It always stores whole people: there is no rounding to choose, but the map
	// display filter applies as on any raster-pixel grid.
	projectStore.config.aggregation = { method: 'legacy_grid' };
	const screen = await mount();
	await screen.getByText('Advanced settings').click();
	await expect.element(screen.getByText('Hide sparsely-populated cells')).toBeInTheDocument();
	expect(screen.getByText('Round to whole people').query()).toBeNull();
});

test('the canonical lattice has no advanced settings, so no disclosure', async () => {
	// The AggregationEditor forces the threshold off (and rounding off outside
	// raster_pixels) under canonical — an "Advanced settings" disclosure would
	// open onto nothing, so it must not render at all.
	projectStore.config.aggregation = {
		method: 'canonical',
		active_grid_name: 'g1_mollweide_100m'
	};
	const screen = await mount();
	// The editor did mount (so the absence checks cannot pass vacuously)…
	await expect.element(screen.getByLabelText('Source')).toHaveValue('ghsl');
	// …and nothing advanced is offered.
	await expect.element(screen.getByText('Advanced settings')).not.toBeInTheDocument();
	await expect.element(screen.getByText('Round to whole people')).not.toBeInTheDocument();
});
