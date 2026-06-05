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

import Harness from './PopulationEditorTestHarness.svelte';
import { projectStore } from '$lib/stores/project.svelte';

beforeEach(() => {
	localStorage.clear();
	projectStore.id = 'p-test';
	// Seed default: raster_grid + GHS-POP preset, no raster file yet.
	projectStore.config.sources.population = {
		loader: 'raster_grid_loader',
		preset: 'ghs_pop_2023a',
		params: {}
	};
});

function mount() {
	return render(Harness, { client: new QueryClient() });
}

test('shows the dropzone when no raster is configured', async () => {
	const screen = mount();
	await expect.element(screen.getByText(/population raster \(geotiff\)/i)).toBeInTheDocument();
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
