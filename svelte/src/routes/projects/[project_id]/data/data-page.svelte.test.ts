import { render } from 'vitest-browser-svelte';
import { beforeEach, expect, test, vi } from 'vitest';
import { QueryClient } from '@tanstack/svelte-query';

const { get } = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock('#lib/api/client.js', () => ({
	api: { GET: get, POST: vi.fn(), PUT: vi.fn().mockResolvedValue({ error: undefined }) }
}));
vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
// WebGL is unavailable in the browser runner; the map is stubbed everywhere.
vi.mock('#lib/components/widgets/MapPreview.svelte', async () => ({
	default: (await import('#lib/test/MapPreviewStub.svelte')).default
}));

import Harness from './DataPageTestHarness.svelte';
import { formatBytes } from '#lib/utils.js';
import { projectStore } from '#lib/stores/project.svelte.js';

const sampleItem = {
	id: 'a1',
	zone: 'raw',
	file_name: 'es_2024_clip.tif',
	storage_uri: '/cache/population/es_2024_clip.tif',
	format: 'geotiff',
	sha256: 'ab'.repeat(32),
	size_bytes: 12345678,
	retrieved_at: '2026-06-12T10:00:00Z',
	provider: 'worldpop',
	title: 'WorldPop 100m',
	license: 'CC-BY-4.0',
	attribution: 'WorldPop',
	source_slot: 'population',
	ingestion_run_id: 'r1',
	metadata: {},
	source: {
		slot: 'population',
		integration_role: 'population',
		storage_type: 'raster',
		loader: 'raster_grid_loader',
		preset_id: null,
		short_name: 'WorldPop',
		citations: ['WorldPop (2025). Global High Resolution Population Denominators.'],
		methodology_url: null,
		source_url: null,
		coverage_spatial: 'Global (per-country)',
		coverage_temporal_from: '2000-01-01',
		coverage_temporal_to: '2030-12-31',
		upstream_version: 'WorldPop-R2025A',
		last_known_upstream_version: null,
		expected_update_frequency: 'irregular',
		freshness: 'unknown'
	},
	spatial: {
		bbox: [-15.9, 27.9, -15.3, 28.2],
		crs: 'EPSG:4326',
		gsd: 92.77,
		resolution: '0.000833° × 0.000833°'
	},
	ingest: {
		run_id: 'r1',
		status: 'succeeded',
		started_at: '2026-06-12T09:58:00Z',
		completed_at: '2026-06-12T10:00:00Z',
		error: null,
		code_version: 'abc1234/2.0.0',
		source_content_sha256: 'cd'.repeat(32)
	}
};

const osmItem = {
	...sampleItem,
	id: 'a2',
	file_name: 'canarias-latest.osm.pbf',
	storage_uri: '/cache/osm/canarias-latest.osm.pbf',
	format: 'pbf',
	size_bytes: 4096,
	provider: 'OpenStreetMap',
	title: 'OpenStreetMap planet extract (Geofabrik)',
	license: 'ODbL-1.0',
	source_slot: 'osm',
	ingestion_run_id: 'r2',
	spatial: null,
	source: {
		...sampleItem.source,
		slot: 'osm',
		integration_role: 'osm',
		loader: 'osm_loader',
		citations: ['© OpenStreetMap contributors'],
		expected_update_frequency: 'weekly',
		freshness: 'due'
	},
	ingest: { ...sampleItem.ingest, run_id: 'r2' }
};

beforeEach(() => {
	get.mockReset();
	projectStore.id = 'p1';
	projectStore.config = { ...projectStore.config, name: 'Test City' };
});

test('groups the inventory by source and shows provenance', async () => {
	get.mockResolvedValue({ data: { items: [sampleItem, osmItem] }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('WorldPop 100m')).toBeInTheDocument();
	await expect
		.element(screen.getByText('OpenStreetMap planet extract (Geofabrik)'))
		.toBeInTheDocument();
	await expect.element(screen.getByText('2 of 2 sources')).toBeInTheDocument();
	expect(get.mock.calls[0][0]).toBe('/api/v1/projects/{project_id}/assets');
});

test('renders a freshness verdict per source', async () => {
	get.mockResolvedValue({ data: { items: [sampleItem, osmItem] }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('Update due')).toBeInTheDocument();
	await expect.element(screen.getByText('No cadence declared')).toBeInTheDocument();
});

test('search filters the sources and updates the count', async () => {
	get.mockResolvedValue({ data: { items: [sampleItem, osmItem] }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await screen.getByRole('textbox', { name: /search sources/i }).fill('worldpop');
	await expect.element(screen.getByText('1 of 2 sources')).toBeInTheDocument();
	expect(screen.getByText('OpenStreetMap planet extract (Geofabrik)').query()).toBeNull();
});

test('expanding a source reveals CRS, extent, citation — and exactly one map', async () => {
	get.mockResolvedValue({ data: { items: [sampleItem] }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	// Collapsed: the detail block and its map are not mounted.
	expect(screen.getByTestId('map-stub').query()).toBeNull();

	await screen.getByRole('button', { name: /WorldPop 100m population/ }).click();
	await expect.element(screen.getByText('EPSG:4326')).toBeInTheDocument();
	await expect.element(screen.getByText('-15.9, 27.9, -15.3, 28.2')).toBeInTheDocument();
	await expect
		.element(screen.getByText(/Global High Resolution Population Denominators/))
		.toBeInTheDocument();
	// One map at a time, since each holds a WebGL context: the accordion is what
	// keeps it to one.
	await expect.element(screen.getByTestId('map-stub')).toBeInTheDocument();
	expect(screen.getByTestId('map-stub').elements()).toHaveLength(1);

	await screen.getByRole('button', { name: /WorldPop 100m population/ }).click();
	await expect.element(screen.getByText('EPSG:4326')).not.toBeInTheDocument();
});

test('shows the vintage that was fetched, and the project target year when it differs', async () => {
	const fetched = {
		...sampleItem,
		vintage: {
			year: 2025,
			projection: true,
			release: 'R2023A',
			variant: null,
			warnings: ['2025 is a projection, not an observation']
		}
	};
	get.mockResolvedValue({ data: { items: [fetched] }, error: undefined });
	// The year asked for is the project's own, not something recorded on the run.
	projectStore.config.target_year = 2026;
	const screen = await render(Harness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /WorldPop 100m population/ }).click();
	await expect.element(screen.getByText('Vintage used')).toBeInTheDocument();
	await expect
		.element(screen.getByText('2025 (projection) · target year 2026'))
		.toBeInTheDocument();

	// A project whose target year IS the vintage used has nothing to explain.
	projectStore.config.target_year = 2025;
	await expect.element(screen.getByText('2025 (projection)', { exact: true })).toBeInTheDocument();
});

test('an uploaded raster has no vintage cell', async () => {
	get.mockResolvedValue({ data: { items: [sampleItem] }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /WorldPop 100m population/ }).click();
	expect(screen.getByText('Vintage used').query()).toBeNull();
});

test('empty inventory points to the Analysis workflow and offers no search', async () => {
	get.mockResolvedValue({ data: { items: [] }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText(/nothing ingested yet/i)).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: 'Analysis' }))
		.toHaveAttribute('href', '/projects/p1/analysis');
	// Nothing to search: the toolbar must not render on an empty inventory.
	expect(screen.getByRole('textbox', { name: /search sources/i }).query()).toBeNull();
});

const read = (layer: string, dataset: string, found: number, from: string) => ({
	layer,
	dataset,
	provider: `${dataset} publisher`,
	attribution: `${dataset} attribution`,
	license: `${dataset} terms`,
	source_url: `https://example.org/${layer}`,
	period_from: from,
	period_to: '2025-08-31',
	scenes_found: found,
	ingest: sampleItem.ingest
});
const reads = [
	read('ndvi_year', 'Sentinel-2 L2A', 279, '2025-01-01'),
	read('landsat_hot_season', 'Landsat Collection 2 Level-2', 54, '2025-05-01'),
	read('s2_hot_season', 'Sentinel-2 L2A', 120, '2025-05-01')
];

test('a satellite dataset is one source, whatever the number of layers read from it', async () => {
	get.mockResolvedValue({ data: { items: [sampleItem], reads }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('3 of 3 sources')).toBeInTheDocument();
	// scenes in place of a size: nothing is kept on disk
	await expect.element(screen.getByText('399 scenes')).toBeInTheDocument();
	await expect.element(screen.getByText('54 scenes')).toBeInTheDocument();

	await screen.getByRole('button', { name: /Sentinel-2 L2A/ }).click();
	await expect.element(screen.getByText('Sentinel-2 L2A publisher')).toBeInTheDocument();
	await expect.element(screen.getByText('Sentinel-2 L2A terms')).toBeInTheDocument();
	await expect.element(screen.getByText('NDVI, year')).toBeInTheDocument();
	await expect.element(screen.getByText('279 scenes')).toBeInTheDocument();
	// the last day read, not the day after it
	await expect.element(screen.getByText(/Aug 31, 2025/).first()).toBeInTheDocument();
	await expect.element(screen.getByText('Vegetation and built-up, hot season')).toBeInTheDocument();
	await expect.element(screen.getByText('120 scenes')).toBeInTheDocument();
	await expect.element(screen.getByText(/no file is kept/i)).toBeInTheDocument();
	await expect
		.element(screen.getByRole('link', { name: /Dataset/ }))
		.toHaveAttribute('href', 'https://example.org/ndvi_year');
	// a read has no footprint of its own: no map
	expect(screen.getByTestId('map-stub').query()).toBeNull();
});

test('search finds a dataset by a layer read from it', async () => {
	get.mockResolvedValue({ data: { items: [sampleItem], reads }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await screen.getByRole('textbox', { name: /search sources/i }).fill('surface temperature');
	await expect.element(screen.getByText('1 of 3 sources')).toBeInTheDocument();
	await expect.element(screen.getByText('Landsat Collection 2 Level-2')).toBeInTheDocument();
	expect(screen.getByText('WorldPop 100m').query()).toBeNull();
});

test('a project that only read scenes still has an inventory', async () => {
	get.mockResolvedValue({ data: { items: [], reads: reads.slice(1, 2) }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('1 of 1 source')).toBeInTheDocument();
	expect(screen.getByText(/nothing ingested yet/i).query()).toBeNull();
});

test('a layer that found no scene says so', async () => {
	get.mockResolvedValue({
		data: { items: [], reads: [read('landsat_hot_season', 'Landsat', 0, '2025-05-01')] },
		error: undefined
	});
	const screen = await render(Harness, { client: new QueryClient() });
	await screen.getByRole('button', { name: /Landsat/ }).click();
	await expect.element(screen.getByText('No scene found')).toBeInTheDocument();
});

test('a dataset that is not read by scene shows the release it was read at', async () => {
	const zones = {
		...read('urban_heat', 'Global map of local climate zones', 0, '2025-05-01'),
		period_from: null,
		period_to: null,
		scenes_found: null,
		release: 'v3.0.0'
	};
	get.mockResolvedValue({ data: { items: [], reads: [zones] }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	await expect.element(screen.getByText('1 of 1 source')).toBeInTheDocument();
	// the release where a satellite dataset shows its scenes
	await expect.element(screen.getByText('v3.0.0').first()).toBeInTheDocument();
	expect(screen.getByText(/scene/).query()).toBeNull();

	await screen.getByRole('button', { name: /Global map of local climate zones/ }).click();
	// read for the urban heat step; no period, no scenes, and no word on scenes
	await expect.element(screen.getByText('Urban heat', { exact: true })).toBeInTheDocument();
	expect(screen.getByText(/no file is kept/i).query()).toBeNull();
	expect(screen.getByText(/No scene found/).query()).toBeNull();
});

test('a dataset with no release to show leaves no empty line', async () => {
	const climate = {
		...read('landsat_hot_season', 'CHELSA', 0, '2025-05-01'),
		period_from: null,
		period_to: null,
		scenes_found: null
	};
	get.mockResolvedValue({ data: { items: [], reads: [climate] }, error: undefined });
	const screen = await render(Harness, { client: new QueryClient() });
	const card = screen.getByRole('button', { name: /CHELSA/ });
	await expect.element(card).toBeInTheDocument();
	// its name and how many steps read it; nothing between
	expect(card.element().textContent?.replace(/\s+/g, ' ').trim()).toBe('CHELSA 1 use');
});

test('formatBytes humanizes sizes', () => {
	expect(formatBytes(null)).toBe('—');
	expect(formatBytes(512)).toBe('512 B');
	expect(formatBytes(2048)).toBe('2.0 KB');
	expect(formatBytes(12345678)).toBe('11.8 MB');
});
