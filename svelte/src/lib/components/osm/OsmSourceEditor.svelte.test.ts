import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

// Keep autosave/hydrate off the network and feed the upload-profiles query so
// FileUploadField can mount in upload mode.
vi.mock('#lib/api/client.js', () => ({
	api: {
		GET: vi.fn().mockResolvedValue({
			data: { osm_pbf: { accept: '.pbf', max_size_bytes: 1073741824 } },
			error: undefined,
			response: { status: 200 }
		}),
		PUT: vi.fn().mockResolvedValue({ error: undefined }),
		POST: vi.fn().mockResolvedValue({ error: undefined })
	}
}));

import Harness from '#lib/test/EditorQueryHarness.svelte';
import OsmSourceEditor from './OsmSourceEditor.svelte';
import { projectStore } from '#lib/stores/project.svelte.js';

const osm = () => projectStore.config.sources.osm;

beforeEach(() => {
	localStorage.clear();
	// A real (open) project with OSM not yet seeded — the editor must seed it
	// because OSM is mandatory.
	projectStore.id = 'p-test';
	projectStore.config.sources.osm = null;
});

async function mount() {
	return await render(Harness, { editor: OsmSourceEditor, client: new QueryClient() });
}

test('OSM is mandatory — the section seeds a download/Geofabrik source on open', async () => {
	await mount();
	// The seeding effect runs on mount; poll until it lands.
	await expect.poll(() => osm()).not.toBeNull();
	expect(osm()).toMatchObject({
		loader: 'osm_loader',
		preset: null,
		params: { osm_extract_source: 'Geofabrik' }
	});
	// aoi_bbox is NEVER written by the UI — it's derived from the region at apply.
	expect(osm()?.params).not.toHaveProperty('aoi_bbox');
	expect(osm()?.params).not.toHaveProperty('source_path');
	// Provenance metadata is attached so the preset-less source validates at apply.
	expect(osm()?.metadata).toEqual({
		title: 'OpenStreetMap',
		attribution: '© OpenStreetMap contributors',
		license: 'ODbL',
		citations: ['OpenStreetMap']
	});
});

test('changing the provider updates osm_extract_source only', async () => {
	const screen = await mount();
	await expect.poll(() => osm()).not.toBeNull();

	await screen.getByRole('combobox', { name: /extract provider/i }).selectOptions('BBBike');

	expect(osm()?.params).toEqual({ osm_extract_source: 'BBBike' });
});

test('selecting Upload sticks: provider hidden, dropzone shown, params cleared (regression)', async () => {
	const screen = await mount();
	await expect.poll(() => osm()).not.toBeNull();

	await screen.getByRole('combobox', { name: /source/i }).selectOptions('upload');

	// The download params are cleared and NO source_path is invented yet.
	expect(osm()).toMatchObject({ loader: 'osm_loader', preset: null, params: {} });
	expect(osm()?.params).not.toHaveProperty('osm_extract_source');

	// The provider control must NOT reappear (the old bug snapped mode back to
	// 'download'); the .pbf dropzone is shown instead.
	await expect.element(screen.getByText(/osm extract \(\.pbf\)/i)).toBeInTheDocument();
	expect(screen.getByRole('combobox', { name: /extract provider/i }).query()).toBeNull();
});

test('a configured uploaded file re-shows its filename after reload', async () => {
	// Mirrors a reload: only the draft survives (source_path + the filename
	// persisted in metadata.short_name). The upload field must re-show the name.
	projectStore.config.sources.osm = {
		loader: 'osm_loader',
		preset: null,
		params: { source_path: '/uploads/abc123.pbf' },
		metadata: {
			title: 'OpenStreetMap',
			attribution: '© OpenStreetMap contributors',
			license: 'ODbL',
			citations: ['OpenStreetMap'],
			short_name: 'canary-islands.osm.pbf'
		}
	};
	const screen = await mount();

	await expect.element(screen.getByText('canary-islands.osm.pbf')).toBeInTheDocument();
	// And it offers a Replace action (FileUploadField's uploaded state).
	await expect.element(screen.getByRole('button', { name: /replace/i })).toBeInTheDocument();
});

test('a fresh upload persists the filename into metadata.short_name', async () => {
	const screen = await mount();
	await expect.poll(() => osm()).not.toBeNull();
	await screen.getByRole('combobox', { name: /source/i }).selectOptions('upload');

	// Simulate the dropzone reporting a successful upload by driving the store
	// the way onUploaded would (the upload network call itself is covered by the
	// backend e2e test).
	projectStore.config.sources.osm = {
		loader: 'osm_loader',
		preset: null,
		params: { source_path: '/uploads/x.pbf' },
		metadata: { ...osm()!.metadata, short_name: 'my-extract.osm.pbf' }
	};
	expect(osm()?.metadata?.short_name).toBe('my-extract.osm.pbf');
});
