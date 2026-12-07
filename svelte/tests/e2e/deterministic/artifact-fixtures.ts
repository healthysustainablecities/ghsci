import type { Page, Route } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { FileSource, PMTiles } from 'pmtiles';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { components } from '#lib/api/schema.js';
import { GTFS_CANDIDATES, GTFS_CHECKS, GTFS_DAYS, GTFS_DOWNLOAD_READY } from './gtfs-fixtures';

export const FIXTURE_PROJECT_ID = '00000000-0000-4000-8000-000000000001';

/** The most features a layer is drawn from GeoJSON with: one more and the
 *  manifest serves it as tiles (`GEOJSON_MAX_FEATURES`, `layer_registry.py`). */
export const GEOJSON_MAX_FEATURES = 15_000;

/** The two metrics baked into the grid tiles, so a journey can switch between
 *  them: result set id → indicator slug. */
export const BAKED_RESULT_SETS: Record<string, string> = {
	'00000000-0000-4000-8000-000000000002': 'access_to_fresh_food',
	'00000000-0000-4000-8000-000000000004': 'access_to_public_transport'
};
const TRANSIT = {
	slug: 'access_to_public_transport',
	name: 'Access to public transport',
	summary: 'People with a frequent transit stop nearby.'
};
/** A grid metric the archive does not carry: it paints from the dynamic tile route
 *  (`?indicator=`), which the fixture answers from the archive's dynamic twin. */
export const UNBAKED_METRIC = {
	resultSetId: '00000000-0000-4000-8000-000000000005',
	slug: 'access_to_healthcare',
	name: 'Access to healthcare',
	summary: 'People with a clinic nearby.'
};

type Status = 'missing' | 'current' | 'stale' | 'running' | 'failed' | 'incomplete';
type Reason =
	| 'missing_map_layers'
	| 'missing_indicator_results'
	| 'settings_changed'
	| 'region_changed'
	| 'indicator_settings_changed'
	| 'previous_run_failed';

export type ArtifactScenario = {
	configured: boolean;
	overall: Status;
	mapLayers: Status;
	indicators: Status;
	results: Status;
	reasons?: Reason[];
	hasLayers: boolean;
	hasRenderableResults: boolean;
	hasComputedResults?: boolean;
	/** How the manifest serves the grid: GeoJSON, or tiles from the PMTiles fixture. */
	grid?: 'geojson' | 'mvt';
	/** False: the archive carries no metric (built before the results were), so
	 *  every grid metric paints from the dynamic route. */
	tilesBake?: boolean;
	/** An open-space input layer of this many polygons, drawn from GeoJSON. */
	openSpaces?: number;
	/** The year's NDVI as a raster input layer over the study area. */
	satellite?: boolean;
	/** The workspace's rendered reports; none by default. */
	reports?: { status: 'absent' | 'available' | 'updating' | 'stale' | 'failed'; items: unknown[] };
	/** How the project card states the condition: the state block's title, or for
	 *  a project that is up to date, the pill alone. */
	expectedState: RegExp;
};

const artifactScenario = (
	expectedState: RegExp,
	overrides: Partial<Omit<ArtifactScenario, 'expectedState'>> = {}
): ArtifactScenario => ({
	configured: true,
	overall: 'missing',
	mapLayers: 'missing',
	indicators: 'missing',
	results: 'missing',
	hasLayers: false,
	hasRenderableResults: false,
	expectedState,
	...overrides
});

/** The release state matrix. Each entry is a complete server snapshot, not a
 * sequence of mutable browser mocks, so a test is reproducible and order-free. */
export const ARTIFACT_SCENARIOS = {
	unconfigured: artifactScenario(/set up the project/i, { configured: false }),
	ready_to_run: artifactScenario(/ready to run/i),
	preparation_running: artifactScenario(/running the workflow/i, {
		overall: 'running',
		mapLayers: 'running'
	}),
	prepared_only: artifactScenario(/results are out of date/i, {
		overall: 'incomplete',
		mapLayers: 'current',
		reasons: ['missing_indicator_results'],
		hasLayers: true
	}),
	indicator_computation_running: artifactScenario(/running the workflow/i, {
		overall: 'running',
		mapLayers: 'current',
		indicators: 'running',
		results: 'running',
		hasLayers: true
	}),
	current: artifactScenario(/^up to date$/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasRenderableResults: true
	}),
	current_dynamic: artifactScenario(/^up to date$/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasRenderableResults: true,
		tilesBake: false
	}),
	current_tiles: artifactScenario(/^up to date$/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasRenderableResults: true,
		grid: 'mvt'
	}),
	current_satellite: artifactScenario(/^up to date$/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasRenderableResults: true,
		grid: 'mvt',
		openSpaces: 4,
		satellite: true
	}),
	current_open_spaces: artifactScenario(/^up to date$/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasRenderableResults: true,
		openSpaces: GEOJSON_MAX_FEATURES
	}),
	settings_stale: artifactScenario(/results are out of date/i, {
		overall: 'stale',
		mapLayers: 'stale',
		indicators: 'stale',
		results: 'stale',
		reasons: ['settings_changed'],
		hasLayers: true,
		hasRenderableResults: true
	}),
	region_stale: artifactScenario(/results are out of date/i, {
		overall: 'stale',
		mapLayers: 'stale',
		indicators: 'stale',
		results: 'stale',
		reasons: ['region_changed'],
		hasLayers: true,
		hasRenderableResults: true
	}),
	preparation_failed: artifactScenario(/last run stopped/i, {
		overall: 'failed',
		mapLayers: 'failed',
		reasons: ['previous_run_failed']
	}),
	indicator_computation_failed: artifactScenario(/last run stopped/i, {
		overall: 'failed',
		mapLayers: 'current',
		indicators: 'failed',
		results: 'failed',
		reasons: ['previous_run_failed'],
		hasLayers: true
	}),
	replacement_running: artifactScenario(/running the workflow/i, {
		overall: 'running',
		mapLayers: 'current',
		indicators: 'running',
		results: 'running',
		hasLayers: true,
		hasRenderableResults: true
	}),
	current_without_map_results: artifactScenario(/^up to date$/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasComputedResults: true
	})
} satisfies Record<string, ArtifactScenario>;

const component = (status: Status, reasons: readonly Reason[] = []) => ({
	status,
	run_id: status === 'running' || status === 'failed' ? 'run-fixture' : null,
	completed_at: status === 'current' ? '2026-01-01T12:00:00Z' : null,
	reason_codes: reasons
});

// The study area every scenario shares: the region preview and resolve answer
// with it, and the region layer draws it.
const STUDY_AREA = {
	type: 'Polygon',
	coordinates: [
		[
			[7.6, 45.0],
			[7.7, 45.0],
			[7.7, 45.1],
			[7.6, 45.1],
			[7.6, 45.0]
		]
	]
};

/** `?format=summary`: exact counts and a 101-point percentile sample. */
const summaryOf = (resultSetId: string, slug: string) => ({
	result_set_id: resultSetId,
	indicator_slug: slug,
	grain: 'grid_cell',
	count: GRID_FIXTURE.cells.length,
	finite_count: GRID_FIXTURE.cells.length,
	min: 0,
	max: 100,
	percentiles: Array.from({ length: 101 }, (_, index) => index)
});

/** `?format=classes`: the cells and people in each class the legend draws, counted
 *  from the grid's own cells the way the server counts them (a value at a break
 *  is in the class above it, as the map's `step` paints it). */
const classesOf = (resultSetId: string, slug: string, breaks: number[]) => {
	const cells = breaks.map(() => 0).concat(0);
	const population = breaks.map(() => 0).concat(0);
	for (const cell of GRID_FIXTURE.cells) {
		const value = cell.values[slug];
		if (!Number.isFinite(value)) continue;
		const index = breaks.filter((stop) => stop <= value).length;
		cells[index] += 1;
		population[index] += cell.population_total;
	}
	return {
		result_set_id: resultSetId,
		indicator_slug: slug,
		grain: 'grid_cell',
		breaks,
		cells,
		population
	};
};

/** The grid archive, built by scripts/make_grid_pmtiles_fixture.py the way the
 *  server builds a baked grid, and its sidecar: the only source of the cells'
 *  ids, centres and values. The committed 2×2 grid, or one generated for the
 *  timing qualification, which points GHSCI_GRID_FIXTURE_DIR at it. */
const GRID_DIR =
	process.env.GHSCI_GRID_FIXTURE_DIR ?? fileURLToPath(new URL('./fixtures/', import.meta.url));
export const GRID_FIXTURE = JSON.parse(readFileSync(join(GRID_DIR, 'grid_cell.json'), 'utf8')) as {
	bbox: [number, number, number, number];
	native_min_zoom: number;
	baked: string[];
	cells: {
		id: string;
		row: number;
		col: number;
		center: [number, number];
		population_total: number;
		values: Record<string, number>;
	}[];
};
const GRID_ARCHIVE = readFileSync(join(GRID_DIR, 'grid_cell.pmtiles'));
/** The configuration schema the API serves, as the backend tests pin it. */
const CONFIG_SCHEMA: unknown = JSON.parse(
	readFileSync(
		fileURLToPath(
			new URL('../../../../tests/fixtures/project_config_schema_baseline.json', import.meta.url)
		),
		'utf8'
	)
);
/** What the dynamic tile route serves: the same cells and blocks, carrying every
 *  grid metric, the unbaked one included. */
const DYNAMIC_TILES = new PMTiles(
	new FileSource(new File([readFileSync(join(GRID_DIR, 'grid_cell_dynamic.pmtiles'))], 'dynamic'))
);

/** Every grid metric the fixture serves: result set id → slug. */
const GRID_RESULT_SETS: Record<string, string> = {
	...BAKED_RESULT_SETS,
	[UNBAKED_METRIC.resultSetId]: UNBAKED_METRIC.slug
};

/** `GET …/tiles/grid_cell/{z}/{x}/{y}.mvt?indicator=`, as the route answers it: the
 *  tile, 204 where it holds nothing, 404 for a result set it does not know. */
async function dynamicTile(route: Route, url: URL): Promise<void> {
	const indicator = url.searchParams.get('indicator');
	if (indicator !== null && !(indicator in GRID_RESULT_SETS)) {
		return json(route, { detail: 'Result set not found' }, 404);
	}
	const [z, x, y] = url.pathname
		.replace(/\.mvt$/, '')
		.split('/')
		.slice(-3)
		.map(Number);
	const tile = await DYNAMIC_TILES.getZxy(z, x, y);
	if (!tile?.data.byteLength) return route.fulfill({ status: 204 });
	return route.fulfill({
		status: 200,
		contentType: 'application/vnd.mapbox-vector-tile',
		headers: { 'cache-control': 'private, max-age=31536000, immutable' },
		body: Buffer.from(tile.data)
	});
}

/** The grid's manifest entry, as `layers_service.py` builds it for each transport.
 *  A pyramid layer always has tiles, here the fixture archive, and advertises
 *  their native zoom; `transport` says how the input layer draws. */
function gridLayer(transport: 'geojson' | 'mvt', baked: boolean) {
	const base = `/api/v1/projects/${FIXTURE_PROJECT_ID}`;
	return {
		type_slug: 'grid_cell',
		name: 'Population',
		role: 'input',
		theme: 'population',
		surface: true,
		transport,
		count: GRID_FIXTURE.cells.length,
		render_as: 'fill',
		color: '#6366f1',
		z_index: 1,
		minzoom: 0,
		maxzoom: 14,
		native_min_zoom: GRID_FIXTURE.native_min_zoom,
		cluster: false,
		default_visible: true,
		scenario_aware: false,
		choropleth_attribute: 'population_total',
		baked_result_sets: baked
			? Object.fromEntries(Object.entries(BAKED_RESULT_SETS).map(([id, slug]) => [slug, [id]]))
			: {},
		geojson_url: transport === 'geojson' ? `${base}/layers/grid_cell/geojson` : null,
		tile_url_template: `${base}/tiles/grid_cell/{z}/{x}/{y}.mvt`,
		pmtiles_url: `${base}/tile-archives/grid_cell.pmtiles?v=fixture-generation-1`
	} satisfies components['schemas']['LayerManifestEntry'];
}

/** The open-space layer's manifest entry: a GeoJSON layer, as the server lists one
 *  at or under `GEOJSON_MAX_FEATURES`. */
function openSpaceLayer(count: number) {
	return {
		type_slug: 'open_space',
		name: 'Open spaces',
		role: 'input',
		theme: 'green_space',
		surface: false,
		transport: 'geojson',
		count,
		render_as: 'fill',
		color: '#22c55e',
		z_index: 30,
		minzoom: 0,
		maxzoom: null,
		native_min_zoom: null,
		cluster: false,
		default_visible: true,
		scenario_aware: true,
		choropleth_attribute: null,
		baked_result_sets: {},
		geojson_url: `/api/v1/projects/${FIXTURE_PROJECT_ID}/layers/open_space/geojson?v=fixture-generation-1`,
		tile_url_template: null,
		pmtiles_url: null
	} satisfies components['schemas']['LayerManifestEntry'];
}

/** The year's NDVI: a raster layer, as the server lists one that has a file. */
function ndviLayer() {
	return {
		type_slug: 'ndvi_year',
		name: 'NDVI, year',
		role: 'input',
		theme: 'green_space',
		surface: true,
		transport: 'raster',
		count: 1,
		render_as: 'raster',
		color: '#16a34a',
		z_index: 12,
		minzoom: 0,
		maxzoom: null,
		native_min_zoom: null,
		cluster: false,
		default_visible: false,
		scenario_aware: false,
		choropleth_attribute: null,
		baked_result_sets: {},
		geojson_url: null,
		tile_url_template: null,
		pmtiles_url: null,
		raster_url: `/api/v1/projects/${FIXTURE_PROJECT_ID}/layers/ndvi_year/raster?v=fixturekey0000001`,
		value_unit: 'ndvi'
	} satisfies components['schemas']['LayerManifestEntry'];
}

/** `GET …/layers/ndvi_year/raster`: 40 × 40 pixels over the study area, greener to
 *  the east, with a gap in the north-west corner. */
export function ndviRaster() {
	const size = 40;
	const data = new Int16Array(size * size);
	for (let row = 0; row < size; row += 1)
		for (let column = 0; column < size; column += 1)
			data[row * size + column] =
				row < 8 && column < 8 ? -32768 : Math.round((column / (size - 1)) * 9000);
	const [west, south] = STUDY_AREA.coordinates[0][0];
	const [east, north] = STUDY_AREA.coordinates[0][2];
	return {
		width: size,
		height: size,
		bounds: [west, south, east, north],
		scale: 10000,
		nodata: -32768,
		unit: 'ndvi',
		values: Buffer.from(data.buffer).toString('base64')
	};
}

const preparedLayers = (scenario: ArtifactScenario) =>
	scenario.hasLayers
		? [
				gridLayer(scenario.grid ?? 'geojson', bakes(scenario)),
				...(scenario.openSpaces ? [openSpaceLayer(scenario.openSpaces)] : []),
				...(scenario.satellite ? [ndviLayer()] : [])
			]
		: [];

const openSpaceBodies = new Map<number, string>();

/** `GET …/layers/open_space/geojson`, as `feature_collection` shapes it: `count`
 *  parks laid out in rows across the study area, each one a small square. Built
 *  once per size; 15,000 of them is about 4 MB of JSON. */
function openSpaceCollection(count: number): string {
	let body = openSpaceBodies.get(count);
	if (body) return body;
	const [west, south] = STUDY_AREA.coordinates[0][0];
	const [east, north] = STUDY_AREA.coordinates[0][2];
	const columns = Math.ceil(Math.sqrt(count));
	const width = (east - west) / columns;
	const height = (north - south) / Math.ceil(count / columns);
	const features = Array.from({ length: count }, (_, index) => {
		const x = west + (index % columns) * width;
		const y = south + Math.floor(index / columns) * height;
		const id = `00000000-0000-4000-9000-${String(index).padStart(12, '0')}`;
		return {
			type: 'Feature',
			id,
			geometry: {
				type: 'Polygon',
				coordinates: [
					[
						[x, y],
						[x + width * 0.8, y],
						[x + width * 0.8, y + height * 0.8],
						[x, y + height * 0.8],
						[x, y]
					]
				]
			},
			properties: { function: 'park', pub_access: 'yes', name: `Park ${index + 1}`, _id: id }
		};
	});
	body = JSON.stringify({ type: 'FeatureCollection', features, count, truncated: false });
	openSpaceBodies.set(count, body);
	return body;
}

/** A `Range: bytes=a-b` read of the archive, answered the way a static server
 *  answers it: 206 with the slice and its Content-Range. */
function rangeRead(route: Route): Promise<void> {
	const match = /bytes=(\d+)-(\d*)/.exec(route.request().headers()['range'] ?? '');
	if (!match) {
		return route.fulfill({
			status: 200,
			contentType: 'application/octet-stream',
			body: GRID_ARCHIVE
		});
	}
	const start = Number(match[1]);
	const end = Math.min(
		match[2] ? Number(match[2]) : GRID_ARCHIVE.length - 1,
		GRID_ARCHIVE.length - 1
	);
	return route.fulfill({
		status: 206,
		contentType: 'application/octet-stream',
		headers: {
			'accept-ranges': 'bytes',
			'content-range': `bytes ${start}-${end}/${GRID_ARCHIVE.length}`,
			etag: '"fixture-generation-1"'
		},
		body: GRID_ARCHIVE.subarray(start, end + 1)
	});
}

const installed = new WeakMap<Page, { fixture: string; unhandled: string[] }>();

/** Which scenario a page was given, for the evidence report. */
export function fixtureIdOf(page: Page): string | null {
	return installed.get(page)?.fixture ?? null;
}

/** API calls the fixture had no answer for. The page sees a 501, which most
 *  surfaces render as an empty or failed state, so a journey can pass while the
 *  thing it meant to exercise never loaded. */
export function unhandledEndpointsOf(page: Page): string[] {
	return installed.get(page)?.unhandled ?? [];
}

/** Whether the scenario's grid archive carries the baked metrics. */
const bakes = (scenario: ArtifactScenario) =>
	scenario.hasRenderableResults && scenario.tilesBake !== false;

function json(route: Route, body: unknown, status = 200) {
	return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

/** Replace the same-origin API and remote basemap with bounded deterministic
 * responses while leaving routing, stores, queries and components untouched. */
export async function installArtifactFixture(
	page: Page,
	scenario: ArtifactScenario,
	requests?: string[]
): Promise<void> {
	const record = {
		fixture: Object.entries(ARTIFACT_SCENARIOS).find(([, s]) => s === scenario)?.[0] ?? 'custom',
		unhandled: [] as string[]
	};
	installed.set(page, record);
	// A clean slate once per tab, not on every load: a reload must keep what the
	// test saved (the app reloads itself to change language).
	await page.addInitScript(() => {
		if (sessionStorage.getItem('ghsci_fixture_storage')) return;
		sessionStorage.setItem('ghsci_fixture_storage', 'cleared');
		localStorage.clear();
		localStorage.setItem('ghsci_onboarding', JSON.stringify({ welcomeSeen: true }));
	});

	await page.route('https://tiles.openfreemap.org/styles/**', (route) =>
		json(route, { version: 8, name: 'Deterministic test style', sources: {}, layers: [] })
	);

	await page.route('**/api/v1/**', async (route) => {
		const url = new URL(route.request().url());
		requests?.push(`${route.request().method()} ${url.pathname}${url.search}`);
		const path = url.pathname;
		if (path === '/api/v1/auth/me') return json(route, { detail: 'Auth disabled' }, 404);
		// The sign-in page's provider buttons: a deployment with password sign-in only.
		if (path === '/api/v1/auth/providers') {
			return json(route, {
				providers: []
			} satisfies components['schemas']['ProvidersResponse']);
		}
		if (path === '/api/v1/projects') {
			return json(route, [
				{
					project_id: FIXTURE_PROJECT_ID,
					codename: 'deterministic-city',
					name: 'Deterministic City',
					created_at: '2026-01-01T00:00:00Z',
					origin_template_id: null
				}
			]);
		}
		if (path === '/api/v1/projects/cards') {
			return json(route, [
				{
					project_id: FIXTURE_PROJECT_ID,
					codename: 'deterministic-city',
					name: 'Deterministic City',
					created_at: '2026-01-01T00:00:00Z',
					origin_template_id: null,
					country_code: 'GB',
					target_year: 2026,
					status: 'current',
					last_run_at: '2026-01-02T00:00:00Z',
					area_km2: 42.5,
					outline_path: 'M10 10L150 10L150 90L10 90Z'
				}
			] satisfies components['schemas']['ProjectCard'][]);
		}
		if (path === `/api/v1/projects/${FIXTURE_PROJECT_ID}/draft`) {
			return json(route, {
				name: 'Deterministic City',
				codename: 'deterministic-city',
				description: 'Stable browser-test fixture',
				target_year: 2025,
				country: scenario.configured ? { code: 'IT' } : null,
				region: scenario.configured
					? {
							kind: 'place',
							query: 'Deterministic City, Italy',
							country_code: 'IT',
							osm_type: 'relation',
							osm_id: 1
						}
					: { kind: 'place' }
			});
		}
		if (path.endsWith('/analysis/state')) {
			return json(route, {
				project_id: FIXTURE_PROJECT_ID,
				map_layers: component(scenario.mapLayers, scenario.reasons),
				indicators: component(scenario.indicators, scenario.reasons),
				results: component(scenario.results, scenario.reasons),
				overall_status: scenario.overall,
				reasons: scenario.reasons ?? [],
				active_run_id: scenario.overall === 'running' ? 'run-fixture' : null,
				last_failed_phase_run_id: scenario.overall === 'failed' ? 'run-fixture' : null
			});
		}
		if (path.endsWith('/workflow-state')) return json(route, null);
		if (path.endsWith('/workspace')) {
			const artifactStatus = (status: Status) =>
				status === 'current'
					? 'available'
					: status === 'running'
						? 'updating'
						: status === 'stale' || status === 'failed'
							? status
							: 'absent';
			const indicator = (grain: 'grid_cell' | 'region') => ({
				slug: grain === 'grid_cell' ? 'access_to_fresh_food' : 'city_access_to_fresh_food',
				name: 'Access to fresh food',
				description: 'People with a fresh-food destination nearby.',
				category: 'access',
				result_grain: grain,
				computation_kind: 'accessibility',
				value_type: 'numeric',
				unit: 'percent',
				aggregation_method: grain === 'region' ? 'population_weighted_mean' : 'mean',
				result_set_id:
					grain === 'region'
						? '00000000-0000-4000-8000-000000000003'
						: '00000000-0000-4000-8000-000000000002',
				completed_at: '2026-01-01T12:00:00Z',
				network_mode: 'walking'
			});
			const layerItems = preparedLayers(scenario);
			return json(route, {
				schema_version: 1,
				project_id: FIXTURE_PROJECT_ID,
				condition: scenario.overall,
				reason_codes: scenario.reasons ?? [],
				active_workflow_id: scenario.overall === 'running' ? 'run-fixture' : null,
				failed_phase_run_id: scenario.overall === 'failed' ? 'run-fixture' : null,
				readiness: { configured: scenario.configured, runnable: scenario.configured, blockers: [] },
				phases: [],
				actions: !scenario.configured
					? []
					: scenario.overall === 'running'
						? ['view_progress', 'cancel_workflow']
						: scenario.overall === 'failed'
							? ['inspect_failure', 'retry_workflow']
							: scenario.overall === 'current'
								? ['rerun_workflow']
								: scenario.overall === 'stale' || scenario.overall === 'incomplete'
									? ['update_workflow']
									: ['run_workflow'],
				prepared_layers: {
					status: artifactStatus(scenario.mapLayers),
					generation: scenario.hasLayers ? 'fixture-generation-1' : null,
					reason_codes: scenario.reasons ?? [],
					items: layerItems
				},
				map_indicators: {
					status: artifactStatus(scenario.results),
					reason_codes: scenario.reasons ?? [],
					items: scenario.hasRenderableResults
						? [
								indicator('grid_cell'),
								{
									...indicator('grid_cell'),
									slug: TRANSIT.slug,
									name: TRANSIT.name,
									description: TRANSIT.summary,
									result_set_id: '00000000-0000-4000-8000-000000000004'
								},
								{
									...indicator('grid_cell'),
									slug: UNBAKED_METRIC.slug,
									name: UNBAKED_METRIC.name,
									description: UNBAKED_METRIC.summary,
									result_set_id: UNBAKED_METRIC.resultSetId
								}
							]
						: []
				},
				city_indicators: {
					status: artifactStatus(scenario.results),
					reason_codes: scenario.reasons ?? [],
					items:
						scenario.hasComputedResults && !scenario.hasRenderableResults
							? [indicator('region')]
							: []
				},
				area_indicators: { status: 'absent', reason_codes: [], items: [] },
				reports: scenario.reports ?? { status: 'absent', items: [] }
			});
		}
		if (path.endsWith('/layers/ndvi_year/raster')) return json(route, ndviRaster());
		if (path.endsWith('/layers')) {
			return json(route, {
				project_id: FIXTURE_PROJECT_ID,
				scenario_id: null,
				version: 'fixture-generation-1',
				has_data: scenario.hasLayers,
				pipeline_running: scenario.mapLayers === 'running',
				compute_running: scenario.indicators === 'running',
				data_state: scenario.mapLayers,
				last_run: null,
				layers: preparedLayers(scenario)
			});
		}
		if (path.endsWith('/indicators')) {
			const computed = scenario.hasComputedResults ?? scenario.hasRenderableResults;
			return json(route, {
				ingested: scenario.hasLayers,
				network_mode: 'walking',
				items: [
					{
						slug: 'access_to_fresh_food',
						name: 'Access to fresh food',
						result_grain: scenario.hasRenderableResults ? 'grid_cell' : 'region',
						computation_kind: 'accessibility',
						value_type: 'numeric',
						unit: 'percent',
						execution_order: 1,
						parameters_schema: {},
						computed,
						result_set_id: computed ? 'result-fixture' : null,
						completed_at: computed ? '2026-01-01T12:00:00Z' : null,
						network_mode: 'walking'
					},
					...(scenario.hasRenderableResults
						? [
								{
									slug: TRANSIT.slug,
									name: TRANSIT.name,
									result_grain: 'grid_cell',
									computation_kind: 'accessibility',
									value_type: 'numeric',
									unit: 'percent',
									execution_order: 2,
									parameters_schema: {},
									computed: true,
									result_set_id: 'result-fixture-transit',
									completed_at: '2026-01-01T12:00:00Z',
									network_mode: 'walking'
								},
								{
									slug: UNBAKED_METRIC.slug,
									name: UNBAKED_METRIC.name,
									result_grain: 'grid_cell',
									computation_kind: 'accessibility',
									value_type: 'numeric',
									unit: 'percent',
									execution_order: 3,
									parameters_schema: {},
									computed: true,
									result_set_id: 'result-fixture-healthcare',
									completed_at: '2026-01-01T12:00:00Z',
									network_mode: 'walking'
								}
							]
						: [])
				]
			});
		}
		if (path === '/api/v1/catalog/metrics') {
			const grains = scenario.hasRenderableResults
				? [
						{
							grain: 'grid_cell',
							slug: 'access_to_fresh_food',
							label: 'Map grid',
							unit_label: 'access score (0–100)',
							basis_note: 'Mean across sample points.'
						}
					]
				: scenario.hasComputedResults
					? [
							{
								grain: 'region',
								slug: 'city_access_to_fresh_food',
								label: 'Whole city',
								unit_label: '% with access',
								basis_note: 'Population-weighted city result.'
							}
						]
					: [];
			return json(route, {
				items: grains.length
					? [
							{
								key: 'fresh_food_access',
								label: 'Access to fresh food',
								summary: 'People with a fresh-food destination nearby.',
								unit_label: '% with access',
								topic: 'access',
								topic_label: 'Access to destinations',
								grains
							},
							...(scenario.hasRenderableResults
								? [
										{
											key: 'public_transport_access',
											label: TRANSIT.name,
											summary: TRANSIT.summary,
											unit_label: '% with access',
											topic: 'access',
											topic_label: 'Access to destinations',
											grains: [
												{
													grain: 'grid_cell',
													slug: TRANSIT.slug,
													label: 'Map grid',
													unit_label: 'access score (0–100)',
													basis_note: 'Mean across sample points.'
												}
											]
										},
										{
											key: 'healthcare_access',
											label: UNBAKED_METRIC.name,
											summary: UNBAKED_METRIC.summary,
											unit_label: '% with access',
											topic: 'access',
											topic_label: 'Access to destinations',
											grains: [
												{
													grain: 'grid_cell',
													slug: UNBAKED_METRIC.slug,
													label: 'Map grid',
													unit_label: 'access score (0–100)',
													basis_note: 'Mean across sample points.'
												}
											]
										}
									]
								: [])
						]
					: []
			});
		}
		if (path === `/api/v1/projects/${FIXTURE_PROJECT_ID}/tile-archives/grid_cell.pmtiles`) {
			return rangeRead(route);
		}
		if (path === '/api/v1/catalog/enums') return json(route, { countries: [] });
		// The picker's catalog: a deployment that ships no templates.
		if (path === '/api/v1/templates') return json(route, []);
		// A deployment previewing Spanish (`i18n.preview_languages`), as staging does.
		if (path === '/api/v1/catalog/languages') {
			return json(route, {
				items: [
					{ tag: 'en', name: 'English', dir: 'ltr', status: 'stable' },
					{ tag: 'es', name: 'español', dir: 'ltr', status: 'preview' }
				]
			});
		}
		// The registry's lattices, as `GET /catalog/grids` lists them.
		if (path === '/api/v1/catalog/grids') {
			return json(route, {
				items: [100, 200, 500, 1000].map((size) => ({
					name: `g1_mollweide_${size}m`,
					cell_size_m: size,
					crs: 'ESRI:54009'
				}))
			});
		}
		if (path === '/api/v1/uploads/profiles') {
			const GiB = 1024 ** 3;
			return json(route, {
				region_boundary: { accept: '.fgb,.geojson,.gpkg,.json', max_size_bytes: 100 * 1024 ** 2 },
				osm_pbf: { accept: '.pbf', max_size_bytes: GiB },
				population_raster: { accept: '.tif,.tiff', max_size_bytes: GiB },
				gtfs_zip: { accept: '.zip', max_size_bytes: GiB }
			} satisfies Record<string, components['schemas']['UploadProfileInfo']>);
		}
		if (path === `/api/v1/projects/${FIXTURE_PROJECT_ID}/layers/region/geojson`) {
			return json(route, {
				type: 'FeatureCollection',
				features: [{ type: 'Feature', properties: {}, geometry: STUDY_AREA }]
			});
		}
		if (
			scenario.openSpaces &&
			path === `/api/v1/projects/${FIXTURE_PROJECT_ID}/layers/open_space/geojson`
		) {
			return route.fulfill({
				status: 200,
				contentType: 'application/json',
				headers: {
					'cache-control': 'private, max-age=31536000, immutable',
					etag: `"open-space-${scenario.openSpaces}"`
				},
				body: openSpaceCollection(scenario.openSpaces)
			});
		}
		// The Overview's city summary: the whole-city figure, when a scenario has one.
		if (path === `/api/v1/projects/${FIXTURE_PROJECT_ID}/city-summary`) {
			const city = scenario.hasComputedResults === true && !scenario.hasRenderableResults;
			return json(route, {
				computed_at: city ? '2026-01-01T12:00:00Z' : null,
				figures: city ? [{ slug: 'city_access_to_fresh_food', value: 72.5, reference: null }] : []
			});
		}
		// The data credits the results map shows before the basemap's.
		if (path === `/api/v1/projects/${FIXTURE_PROJECT_ID}/attribution`) {
			return json(route, {
				credits: [
					{
						role: 'osm',
						name: 'OpenStreetMap',
						attribution: '© OpenStreetMap contributors',
						licence: 'ODbL-1.0',
						licence_stated: true,
						licence_url: 'https://opendatacommons.org/licenses/odbl/1-0/',
						notice: null,
						doi: null,
						url: 'https://www.openstreetmap.org/copyright'
					}
				]
			} satisfies components['schemas']['AttributionResponse']);
		}
		// A grid metric's distribution, and its legend's class counts. Its values ride
		// the tiles: the archive's, or the dynamic route's below.
		const resultSet = /\/indicator-results\/([^/]+)\/values$/.exec(path)?.[1];
		if (resultSet && resultSet in GRID_RESULT_SETS) {
			const format = url.searchParams.get('format');
			if (format === 'classes') {
				const breaks = url.searchParams.getAll('breaks').map(Number);
				return json(route, classesOf(resultSet, GRID_RESULT_SETS[resultSet], breaks));
			}
			if (format !== 'summary')
				return json(route, { detail: 'The map reads summaries and class counts only' }, 422);
			return json(route, summaryOf(resultSet, GRID_RESULT_SETS[resultSet]));
		}
		if (path.startsWith(`/api/v1/projects/${FIXTURE_PROJECT_ID}/tiles/grid_cell/`)) {
			return dynamicTile(route, url);
		}
		// The region picker's two endpoints. The search is what the field calls per
		// keystroke; the resolve is what a pick commits through, and it answers with
		// the pin it was asked for — the page refuses a response naming a different
		// boundary.
		if (path === '/api/v1/regions/place/search') {
			return json(route, {
				candidates: [
					{
						display_name: 'Deterministic City, Piemonte, Italia',
						osm_type: 'relation',
						osm_id: 424242,
						country_code: 'IT',
						place_type: 'administrative',
						area_sqkm: 100
					}
				],
				filtered_out: 1
			});
		}
		if (path === '/api/v1/regions/place/resolve') {
			return json(route, {
				kind: 'place',
				crs: 'EPSG:4326',
				area_sqkm: 100,
				boundary_area_sqkm: 100,
				bbox: [7.6, 45.0, 7.7, 45.1],
				centroid: [7.65, 45.05],
				provenance: { display_name: 'Deterministic City, Piemonte, Italia' },
				geometry_geojson: STUDY_AREA,
				buffer_geojson: null,
				display_name: 'Deterministic City, Piemonte, Italia',
				osm_type: 'relation',
				osm_id: 424242,
				region: {
					kind: 'place',
					query: 'Deterministic City, Piemonte, Italia',
					country_code: 'IT',
					osm_type: 'relation',
					osm_id: 424242,
					buffer_m: 1600
				}
			});
		}
		if (path === '/api/v1/regions/preview') {
			return json(route, {
				kind: 'place',
				crs: 'EPSG:4326',
				boundary_area_sqkm: 100,
				area_sqkm: 100,
				bbox: [7.6, 45.0, 7.7, 45.1],
				centroid: [7.65, 45.05],
				provenance: {},
				geometry_geojson: STUDY_AREA,
				buffer_geojson: null
			} satisfies components['schemas']['RegionSummary']);
		}
		if (path.endsWith('/gtfs/candidates')) return json(route, GTFS_CANDIDATES);
		// A deployment with no Mobility Database token offers no earlier copies.
		if (/\/gtfs\/feeds\/mobilitydatabase\/[^/]+\/datasets$/.test(path))
			return json(route, { available: false, datasets: [] });
		const gtfsCheck = /\/gtfs\/feeds\/mobilitydatabase\/([^/]+)$/.exec(path);
		if (gtfsCheck && GTFS_CHECKS[gtfsCheck[1]]) return json(route, GTFS_CHECKS[gtfsCheck[1]]);
		if (path.endsWith('/gtfs/days')) return json(route, GTFS_DAYS);
		if (path.endsWith('/gtfs/downloads') && route.request().method() === 'POST')
			return json(route, { id: 'd'.repeat(32) }, 202);
		if (/\/gtfs\/downloads\/[0-9a-f]{32}$/.test(path)) return json(route, GTFS_DOWNLOAD_READY);
		// What the Config (YAML) and Open space pages read on opening.
		if (path === '/api/v1/config/schema') return json(route, CONFIG_SCHEMA);
		if (path === '/api/v1/config/annotate') {
			return route.fulfill({
				status: 200,
				contentType: 'application/yaml',
				body: 'name: Deterministic City\n'
			});
		}
		record.unhandled.push(`${route.request().method()} ${path}`);
		return json(route, { detail: `Unhandled deterministic endpoint: ${path}` }, 501);
	});
}
