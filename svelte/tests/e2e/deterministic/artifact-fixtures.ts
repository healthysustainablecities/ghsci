import type { Page, Route } from '@playwright/test';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { crc32, deflateSync } from 'node:zlib';
import proj4 from 'proj4';
import type { components } from '#lib/api/schema.js';
import { GTFS_CANDIDATES, GTFS_CHECKS, GTFS_DAYS, GTFS_DOWNLOAD_READY } from './gtfs-fixtures';

export const FIXTURE_PROJECT_ID = '00000000-0000-4000-8000-000000000001';

/** The most features a layer is drawn from GeoJSON with: one more and the
 *  manifest serves it as tiles (`GEOJSON_MAX_FEATURES`, `layer_registry.py`). */
export const GEOJSON_MAX_FEATURES = 15_000;

const TRANSIT = {
	slug: 'access_to_public_transport',
	name: 'Access to public transport',
	summary: 'People with a frequent transit stop nearby.'
};
/** A third grid metric, so a journey can leave one for another never fetched. */
export const HEALTHCARE = {
	resultSetId: '00000000-0000-4000-8000-000000000005',
	slug: 'access_to_healthcare',
	name: 'Access to healthcare',
	summary: 'People with a clinic nearby.'
};
/** Every grid metric the fixture serves: result set id → slug. */
const GRID_RESULT_SETS: Record<string, string> = {
	'00000000-0000-4000-8000-000000000002': 'access_to_fresh_food',
	'00000000-0000-4000-8000-000000000004': TRANSIT.slug,
	[HEALTHCARE.resultSetId]: HEALTHCARE.slug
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
	/** An open-space input layer of this many polygons, drawn from GeoJSON. */
	openSpaces?: number;
	/** The public-transport metric's unit on the grid, when not the others'. */
	transitUnit?: string;
	/** The year's NDVI as a raster input layer over the study area. */
	satellite?: boolean;
	/** Healthcare is read by walking distance too. */
	walkingAccess?: boolean;
	/** How far each walk is searched, in metres; 2,000 by default. */
	searchLimit?: number;
	/** The workspace's rendered reports; none by default. */
	reports?: { status: 'absent' | 'available' | 'updating' | 'stale' | 'failed'; items: unknown[] };
	/** How the project card states the condition: the state block's title, or for
	 *  a project that is up to date, the pill alone. Null during a run, which only the
	 *  top bar tells, unless it holds back results: then the line over the profile. */
	expectedState: RegExp | null;
};

const artifactScenario = (
	expectedState: RegExp | null,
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
	preparation_running: artifactScenario(null, {
		overall: 'running',
		mapLayers: 'running'
	}),
	prepared_only: artifactScenario(/^out of date: /i, {
		overall: 'incomplete',
		mapLayers: 'current',
		reasons: ['missing_indicator_results'],
		hasLayers: true
	}),
	indicator_computation_running: artifactScenario(null, {
		overall: 'running',
		mapLayers: 'current',
		indicators: 'running',
		results: 'running',
		hasLayers: true
	}),
	current: artifactScenario(/explore results/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasRenderableResults: true
	}),
	current_satellite: artifactScenario(/explore results/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasRenderableResults: true,
		openSpaces: 4,
		satellite: true
	}),
	current_open_spaces: artifactScenario(/explore results/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasRenderableResults: true,
		openSpaces: GEOJSON_MAX_FEATURES
	}),
	settings_stale: artifactScenario(/^out of date: /i, {
		overall: 'stale',
		mapLayers: 'stale',
		indicators: 'stale',
		results: 'stale',
		reasons: ['settings_changed'],
		hasLayers: true,
		hasRenderableResults: true
	}),
	region_stale: artifactScenario(/^out of date: /i, {
		overall: 'stale',
		mapLayers: 'stale',
		indicators: 'stale',
		results: 'stale',
		reasons: ['region_changed'],
		hasLayers: true,
		hasRenderableResults: true
	}),
	preparation_failed: artifactScenario(/last run didn't finish/i, {
		overall: 'failed',
		mapLayers: 'failed',
		reasons: ['previous_run_failed']
	}),
	indicator_computation_failed: artifactScenario(/last run didn't finish/i, {
		overall: 'failed',
		mapLayers: 'current',
		indicators: 'failed',
		results: 'failed',
		reasons: ['previous_run_failed'],
		hasLayers: true
	}),
	replacement_running: artifactScenario(/results come back here/i, {
		overall: 'running',
		mapLayers: 'current',
		indicators: 'running',
		results: 'running',
		hasLayers: true,
		hasRenderableResults: true
	}),
	current_without_map_results: artifactScenario(/explore results/i, {
		overall: 'current',
		mapLayers: 'current',
		indicators: 'current',
		results: 'current',
		hasLayers: true,
		hasComputedResults: true
	})
} satisfies Record<string, ArtifactScenario>;

const component = (status: Status, reasons: readonly Reason[] = [], replaces = false) => ({
	status,
	run_id: status === 'running' || status === 'failed' ? 'run-fixture' : null,
	completed_at: status === 'current' || replaces ? '2026-01-01T12:00:00Z' : null,
	reason_codes: reasons
});

// The study area every scenario shares: the region preview and resolve answer
// with it, and the region layer draws it.
export const STUDY_AREA = {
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

/** A value raster as the server publishes one (ADR 0027): a north-up lattice in
 *  its own CRS, NaN where a cell has no value. */
type Lattice = {
	crs: string;
	transform: [number, number, number, number, number, number];
	width: number;
	height: number;
	values: Float64Array;
	rule: RasterFacts['rule'];
};
type RasterFacts = Omit<components['schemas']['RasterTileJson'], 'tilejson' | 'tiles' | 'tileSize'>;

const WORLD_M = 40075016.686;

/** R-7 quantiles at 101 even steps, both ends included (`percentile_sample`). */
function percentileSample(sorted: number[]): number[] {
	return Array.from({ length: 101 }, (_, k) => {
		const at = (k / 100) * (sorted.length - 1);
		const low = Math.floor(at);
		const high = Math.min(low + 1, sorted.length - 1);
		return sorted[low] + (sorted[high] - sorted[low]) * (at - low);
	});
}

/** `raster_facts`: the code scale, where the lattice lies, and its zooms. */
function rasterFacts(lattice: Lattice): RasterFacts {
	const { crs, width, height } = lattice;
	const [a, , c, , e, f] = lattice.transform;
	const finite = [...lattice.values].filter(Number.isFinite).sort((x, y) => x - y);
	const [vmin, vmax] = [finite[0], finite.at(-1)!];
	const toLngLat = proj4(crs, 'WGS84');
	const toMercator = proj4(crs, 'EPSG:3857');
	const lngs: number[] = [];
	const lats: number[] = [];
	// Every cell corner in Web Mercator: the narrowest cell edge sets `exact_zoom`.
	const corners: [number, number][][] = [];
	let narrowest = Infinity;
	for (let j = 0; j <= height; j += 1) {
		corners.push([]);
		for (let i = 0; i <= width; i += 1) {
			const corner: [number, number] = [c + a * i, f + e * j];
			const [lng, lat] = toLngLat.forward(corner);
			lngs.push(lng);
			lats.push(lat);
			const [mx, my] = toMercator.forward(corner);
			corners[j].push([mx, my]);
			const edge = (k: number, l: number) =>
				Math.hypot(mx - corners[l][k][0], my - corners[l][k][1]);
			if (i > 0) narrowest = Math.min(narrowest, edge(i - 1, j));
			if (j > 0) narrowest = Math.min(narrowest, edge(i, j - 1));
		}
	}
	let exact = 0;
	while (WORLD_M / (256 * 2 ** exact) >= narrowest) exact += 1;
	return {
		vmin,
		step: vmax > vmin ? (vmax - vmin) / (2 ** 24 - 2) : 1,
		rule: lattice.rule,
		crs,
		transform: lattice.transform,
		width,
		height,
		bounds: [Math.min(...lngs), Math.min(...lats), Math.max(...lngs), Math.max(...lats)],
		exact_zoom: exact,
		minzoom: 0,
		maxzoom: exact + 2,
		percentiles: percentileSample(finite)
	};
}

/** An RGB PNG, no alpha, unfiltered rows. */
function png(width: number, height: number, rgb: Buffer): Buffer {
	const chunk = (type: string, data: Buffer) => {
		const body = Buffer.concat([Buffer.from(type, 'latin1'), data]);
		const out = Buffer.alloc(body.length + 8);
		out.writeUInt32BE(data.length, 0);
		body.copy(out, 4);
		out.writeUInt32BE(crc32(body), body.length + 4);
		return out;
	};
	const header = Buffer.alloc(13);
	header.writeUInt32BE(width, 0);
	header.writeUInt32BE(height, 4);
	header[8] = 8; // bit depth
	header[9] = 2; // truecolour
	const rows = Buffer.alloc((width * 3 + 1) * height);
	for (let row = 0; row < height; row += 1)
		rgb.copy(rows, row * (width * 3 + 1) + 1, row * width * 3, (row + 1) * width * 3);
	return Buffer.concat([
		Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
		chunk('IHDR', header),
		chunk('IDAT', deflateSync(rows)),
		chunk('IEND', Buffer.alloc(0))
	]);
}

/** `render_tile`: each pixel takes the code of the cell under its centre, `null`
 *  (204) for a tile with none. ponytail: nearest at every zoom; the server bins
 *  whole cells by centre below `exact_zoom`, which no journey here zooms out to. */
function renderTile(lattice: Lattice, facts: RasterFacts, z: number, x: number, y: number) {
	const [a, , c, , e, f] = lattice.transform;
	const toLattice = proj4('EPSG:3857', lattice.crs);
	const n = 256 * 2 ** z;
	const rgb = Buffer.alloc(256 * 256 * 3);
	let painted = false;
	for (let py = 0; py < 256; py += 1) {
		for (let px = 0; px < 256; px += 1) {
			const [lx, ly] = toLattice.forward([
				((x * 256 + px + 0.5) / n - 0.5) * WORLD_M,
				(0.5 - (y * 256 + py + 0.5) / n) * WORLD_M
			]);
			const col = Math.floor((lx - c) / a);
			const row = Math.floor((ly - f) / e);
			if (col < 0 || col >= lattice.width || row < 0 || row >= lattice.height) continue;
			const value = lattice.values[row * lattice.width + col];
			if (!Number.isFinite(value)) continue;
			const code = Math.round((value - facts.vmin) / facts.step) + 1;
			const at = (py * 256 + px) * 3;
			rgb[at] = code >> 16;
			rgb[at + 1] = (code >> 8) & 255;
			rgb[at + 2] = code & 255;
			painted = true;
		}
	}
	return painted ? png(256, 256, rgb) : null;
}

/** The fixture's value rasters by key, each rendered once on first ask. */
const RASTERS = new Map<string, { lattice: Lattice; facts?: RasterFacts }>();
const RENDERED = new Map<string, Buffer | null>();

/** Publish `lattice` under `key`; its TileJSON address, as the manifest gives it. */
function publishRaster(key: string, lattice: Lattice): string {
	RASTERS.set(key, { lattice });
	return `/api/v1/projects/${FIXTURE_PROJECT_ID}/rasters/${key}.json`;
}

const keyOf = (name: string) => createHash('sha256').update(name).digest('hex');

/** `GET …/rasters/{key}.json` and `…/rasters/{key}/{z}/{x}/{y}.png`, as the
 *  route answers them (404 for a key with no raster); `false` for a path that is
 *  neither. */
function rasterResponse(route: Route, path: string): Promise<void> | false {
	const match = /\/rasters\/([^/]+?)(?:\.json|\/(\d+)\/(\d+)\/(\d+)\.png)$/.exec(path);
	if (!match) return false;
	const raster = RASTERS.get(match[1]);
	if (!raster) return route.fulfill({ status: 404, json: { detail: 'No such raster.' } });
	raster.facts ??= rasterFacts(raster.lattice);
	const headers = { 'cache-control': 'private, max-age=31536000, immutable' };
	if (match[2] === undefined) {
		const tiles = [`/api/v1/projects/${FIXTURE_PROJECT_ID}/rasters/${match[1]}/{z}/{x}/{y}.png`];
		return route.fulfill({
			headers,
			json: {
				...raster.facts,
				tilejson: '3.0.0',
				tiles,
				tileSize: 256
			} satisfies components['schemas']['RasterTileJson']
		});
	}
	const [z, x, y] = match.slice(2).map(Number);
	const tileKey = `${match[1]}/${z}/${x}/${y}`;
	if (!RENDERED.has(tileKey))
		RENDERED.set(tileKey, renderTile(raster.lattice, raster.facts, z, x, y));
	const tile = RENDERED.get(tileKey);
	return tile
		? route.fulfill({ status: 200, contentType: 'image/png', headers, body: tile })
		: route.fulfill({ status: 204, headers });
}

/** The grid: `GHSCI_GRID_SIDE` × `GHSCI_GRID_SIDE` cells of `GHSCI_GRID_CELL_M`
 *  metres (8 × 800 m here; the timing qualification asks for a metro grid) in the
 *  registry grids' Mollweide, around the study area's centre. */
const SIDE = Number(process.env.GHSCI_GRID_SIDE ?? 8);
const CELL_M = Number(process.env.GHSCI_GRID_CELL_M ?? 800);
/** ESRI:54009, as the server states it to proj4js. */
const MOLLWEIDE = '+proj=moll +lon_0=0 +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs';
const GRID_ORIGIN = (() => {
	const [x, y] = proj4('WGS84', MOLLWEIDE, [7.65, 45.05]);
	return [Math.floor(x / CELL_M - SIDE / 2) * CELL_M, Math.ceil(y / CELL_M + SIDE / 2) * CELL_M];
})();
const toGridLngLat = proj4(MOLLWEIDE, 'WGS84');

/** The grid's corner at column edge `i`, row edge `j`, in lng/lat; a fractional
 *  pair is a point inside a cell (`+ 0.5` its centre). */
export const gridPoint = (i: number, j: number): [number, number] =>
	toGridLngLat.forward([GRID_ORIGIN[0] + CELL_M * i, GRID_ORIGIN[1] - CELL_M * j]);

/** A whole number from 0 to 100 for each of the grid's cell indexes. */
const scaled = (index: number) => Math.round((index * 100) / (SIDE * SIDE - 1));

/** The grid's cells, row by row from the north-west: every metric's value and the
 *  people in each. The north-east cell is outside the reporting scope, so no
 *  metric has a value there. */
export const GRID_FIXTURE = {
	cells: Array.from({ length: SIDE * SIDE }, (_, index) => {
		const row = Math.floor(index / SIDE);
		const col = index % SIDE;
		const outside = row === 0 && col === SIDE - 1;
		const fresh = outside ? NaN : scaled(index);
		return {
			row,
			col,
			population_total: 10 + index,
			values: {
				access_to_fresh_food: fresh,
				// Another range than fresh food's, so the two rasters' codes mean
				// different values: one's tiles under the other's stops paint wrong.
				[TRANSIT.slug]: 40 + Math.round(0.6 * (100 - fresh)),
				[HEALTHCARE.slug]: outside ? NaN : scaled((index * 37) % (SIDE * SIDE))
			} as Record<string, number>,
			/** The walk to healthcare in metres; on every ninth square it is past the
			 *  search. */
			walk: outside ? NaN : index % 9 === 0 ? Infinity : (index * 97) % 2000
		};
	})
};

const gridRaster = (values: number[]): Lattice => ({
	crs: MOLLWEIDE,
	transform: [CELL_M, 0, GRID_ORIGIN[0], 0, -CELL_M, GRID_ORIGIN[1]],
	width: SIDE,
	height: SIDE,
	values: Float64Array.from(values),
	rule: 'mean'
});

/** Each grid metric's value raster, as the workspace lists it: result set id →
 *  TileJSON address. */
export const GRID_RASTER_URLS: Record<string, string> = Object.fromEntries(
	Object.entries(GRID_RESULT_SETS).map(([id, slug]) => [
		id,
		publishRaster(keyOf(id), gridRaster(GRID_FIXTURE.cells.map((cell) => cell.values[slug])))
	])
);
const POPULATION_URL = publishRaster(
	keyOf('population_total'),
	gridRaster(GRID_FIXTURE.cells.map((cell) => cell.population_total))
);

/** The walk's two rasters: its metres, and the squares where it is past the search. */
const WALK_KEY = keyOf('walk');
const NO_RESULT_KEY = keyOf('no-result');
publishRaster(
	WALK_KEY,
	gridRaster(GRID_FIXTURE.cells.map(({ walk }) => (walk === Infinity ? NaN : walk)))
);
publishRaster(
	NO_RESULT_KEY,
	gridRaster(GRID_FIXTURE.cells.map(({ walk }) => (walk === Infinity ? 1 : NaN)))
);

/** `?format=summary`: exact counts and a 101-point percentile sample. */
const summaryOf = (resultSetId: string, slug: string) => ({
	result_set_id: resultSetId,
	indicator_slug: slug,
	grain: 'grid_cell',
	count: GRID_FIXTURE.cells.length,
	finite_count: GRID_FIXTURE.cells.filter((cell) => Number.isFinite(cell.values[slug])).length,
	min: 0,
	max: 100,
	percentiles: Array.from({ length: 101 }, (_, index) => index)
});

/** The configuration schema the API serves, as the backend tests pin it. */
const CONFIG_SCHEMA: unknown = JSON.parse(
	readFileSync(
		fileURLToPath(
			new URL('../../../../tests/fixtures/project_config_schema_baseline.json', import.meta.url)
		),
		'utf8'
	)
);

/** The cells and people in each class the legend draws, counted from the grid's own
 *  cells the way the server counts them (a value at a break is in the class above it,
 *  as the map's `step` paints it; a cell without a value is in none). */
const classesOf = (
	valueOf: (cell: (typeof GRID_FIXTURE.cells)[number]) => number,
	breaks: number[]
) => {
	const cells = breaks.map(() => 0).concat(0);
	const population = breaks.map(() => 0).concat(0);
	for (const cell of GRID_FIXTURE.cells) {
		const value = valueOf(cell);
		if (Number.isNaN(value)) continue;
		const index = breaks.filter((stop) => stop <= value).length;
		cells[index] += 1;
		population[index] += cell.population_total;
	}
	return { breaks, cells, population };
};

/** The grid's manifest entry, as `layers_service.py` lists it: Population, drawn
 *  from its value raster. */
function gridLayer() {
	return {
		id: 'population',
		type_slug: 'grid_cell',
		name: 'Population',
		role: 'input',
		theme: 'population',
		surface: true,
		transport: 'raster',
		count: GRID_FIXTURE.cells.length,
		render_as: 'fill',
		color: '#6366f1',
		z_index: 1,
		minzoom: 0,
		maxzoom: null,
		cluster: false,
		default_visible: true,
		scenario_aware: false,
		choropleth_attribute: 'population_total',
		geojson_url: null,
		tile_url_template: null,
		pmtiles_url: null,
		raster_url: POPULATION_URL,
		unit_label: 'people'
	} satisfies components['schemas']['LayerManifestEntry'];
}

/** The open-space layer's manifest entry: a GeoJSON layer, as the server lists one
 *  at or under `GEOJSON_MAX_FEATURES`. */
function openSpaceLayer(count: number) {
	return {
		id: 'open_space',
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
		cluster: false,
		default_visible: true,
		scenario_aware: true,
		choropleth_attribute: null,
		geojson_url: `/api/v1/projects/${FIXTURE_PROJECT_ID}/layers/open_space/geojson?v=fixture-generation-1`,
		tile_url_template: null,
		pmtiles_url: null
	} satisfies components['schemas']['LayerManifestEntry'];
}

/** A satellite composite's band, as ADR 0022 lays one out: 40 × 40 pixels in UTM
 *  zone 32N over the study area, greener to the east, with a gap (no scene) in the
 *  north-west corner. */
const UTM_32N = '+proj=utm +zone=32 +datum=WGS84 +units=m +no_defs';
const NDVI_URL = (() => {
	const size = 40;
	const [west, north] = proj4('WGS84', UTM_32N, [7.6, 45.1]);
	const [east, south] = proj4('WGS84', UTM_32N, [7.7, 45.0]);
	const pixel = Math.max(east - west, north - south) / size;
	const values = Array.from({ length: size * size }, (_, index) => {
		const [row, column] = [Math.floor(index / size), index % size];
		return row < 8 && column < 8 ? NaN : (column / (size - 1)) * 0.9;
	});
	return publishRaster('00000000000000ab.v2.b1', {
		crs: UTM_32N,
		transform: [pixel, 0, west, 0, -pixel, north],
		width: size,
		height: size,
		values: Float64Array.from(values),
		rule: 'nearest'
	});
})();

/** The year's NDVI: a raster layer, as the server lists one that has a file. */
function ndviLayer() {
	return {
		id: 'ndvi_year',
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
		cluster: false,
		default_visible: false,
		scenario_aware: false,
		choropleth_attribute: null,
		geojson_url: null,
		tile_url_template: null,
		pmtiles_url: null,
		raster_url: NDVI_URL,
		value_unit: 'ndvi'
	} satisfies components['schemas']['LayerManifestEntry'];
}

const preparedLayers = (scenario: ArtifactScenario) =>
	scenario.hasLayers
		? [
				gridLayer(),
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

function json(route: Route, body: unknown, status = 200) {
	return route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });
}

const DATED = { describes: '2025', projection: true, hot_season: false };
export const FIXTURE_SOURCES: components['schemas']['DataSource'][] = [
	{
		name: 'WorldPop population, 100 m',
		topics: ['city_profile', 'access', 'walkability', 'density'],
		licences: [{ name: 'CC BY 4.0', url: 'https://creativecommons.org/licenses/by/4.0/' }],
		citations: [
			'Bondarenko M., Priyatikanto R., Tejedor Garavito N. (2025). Constrained estimates of 2015-2030 total number of people per grid square. https://doi.org/10.5258/SOTON/WP00839'
		],
		credit: '© WorldPop',
		page_url: 'https://doi.org/10.5258/SOTON/WP00839',
		paper: false,
		publisher: 'WorldPop, University of Southampton',
		periods: [DATED],
		release: 'R2025A',
		resolution_m: 100,
		retrieved_at: '2026-01-01T00:00:00Z',
		files: [
			{ name: 'worldpop_2025.tif', format: 'GeoTIFF', size_bytes: 56_000, sha256: 'ab'.repeat(32) }
		],
		crs: 'EPSG:4326'
	},
	{
		name: 'Sentinel-2 L2A',
		topics: ['access', 'green_space', 'urban_heat'],
		licences: [{ name: 'Copernicus Sentinel terms', url: 'https://example.org/terms' }],
		citations: [],
		credit: 'Contains modified Copernicus Sentinel data',
		page_url: 'https://example.org/dataset',
		paper: false,
		publisher: 'ESA Copernicus',
		read_through: 'Google Earth Engine',
		periods: [
			{ describes: '2025', projection: false, hot_season: false },
			{ describes: '2025-05-01/2025-08-31', projection: false, hot_season: true }
		],
		resolution_m: 10,
		scenes: 399,
		files: []
	},
	{
		name: 'City census',
		topics: ['density'],
		licences: [],
		citations: [],
		paper: false,
		periods: [],
		files: []
	}
];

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
		// Flat: `projector` reads a place's pixel from a camera seen from above.
		localStorage.setItem('ghsci_map_view', JSON.stringify('flat'));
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
				providers: [],
				signup: false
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
					missing_data: false,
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
				has_data: scenario.mapLayers !== 'missing',
				map_layers: component(scenario.mapLayers, scenario.reasons),
				indicators: component(scenario.indicators, scenario.reasons),
				// A run dates the results it replaces.
				results: component(scenario.results, scenario.reasons, scenario.hasRenderableResults),
				overall_status: scenario.overall,
				reasons: scenario.reasons ?? [],
				active_run_id: scenario.overall === 'running' ? 'run-fixture' : null,
				last_failed_phase_run_id: scenario.overall === 'failed' ? 'run-fixture' : null
			});
		}
		if (path.endsWith('/workflow-state')) return json(route, null);
		// The run history behind the run panel; the fixtures have no earlier runs.
		if (path.endsWith('/workflow-runs')) return json(route, { items: [] });
		if (path.endsWith('/sources')) {
			const has = scenario.mapLayers !== 'missing';
			return json(route, {
				prepared_at: has ? '2026-01-02T00:00:00Z' : null,
				sources: has ? FIXTURE_SOURCES : null
			} satisfies components['schemas']['DataSourcesResponse']);
		}
		if (path.endsWith('/city-snapshots')) return json(route, []);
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
									slug: HEALTHCARE.slug,
									name: HEALTHCARE.name,
									description: HEALTHCARE.summary,
									result_set_id: HEALTHCARE.resultSetId,
									access_key: scenario.walkingAccess ? 'healthcare' : null
								}
							].map((item) => ({ ...item, raster_url: GRID_RASTER_URLS[item.result_set_id] }))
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
									slug: HEALTHCARE.slug,
									name: HEALTHCARE.name,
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
		// The catalog, and the project's view of it: every fixture metric shown by default.
		const projectMetrics = path === `/api/v1/projects/${FIXTURE_PROJECT_ID}/metrics`;
		if (path === '/api/v1/catalog/metrics' || projectMetrics) {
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
			const items = grains.length
				? [
						{
							key: 'fresh_food_access',
							label: 'Access to fresh food',
							summary: 'People with a fresh-food destination nearby.',
							unit_label: '% with access',
							topic: 'access',
							topic_label: 'Access',
							short_label: 'Fresh food',
							group: 'food_shops',
							group_label: 'Food shops',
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
										topic_label: 'Access',
										short_label: 'Public transport',
										group: 'public_transport',
										group_label: 'Public transport',
										grains: [
											{
												grain: 'grid_cell',
												slug: TRANSIT.slug,
												label: 'Map grid',
												unit_label: scenario.transitUnit ?? 'access score (0–100)',
												basis_note: 'Mean across sample points.'
											}
										]
									},
									{
										key: 'healthcare_access',
										label: HEALTHCARE.name,
										summary: HEALTHCARE.summary,
										unit_label: '% with access',
										topic: 'access',
										topic_label: 'Access',
										short_label: 'Healthcare',
										group: null,
										group_label: null,
										grains: [
											{
												grain: 'grid_cell',
												slug: HEALTHCARE.slug,
												label: 'Map grid',
												unit_label: 'access score (0–100)',
												basis_note: 'Mean across sample points.'
											}
										]
									}
								]
							: [
									{
										key: 'public_transport_access',
										label: TRANSIT.name,
										summary: TRANSIT.summary,
										unit_label: '% with access',
										topic: 'access',
										topic_label: 'Access',
										short_label: 'Public transport',
										group: 'public_transport',
										group_label: 'Public transport',
										grains: [
											{
												grain: 'region',
												slug: 'pop_pct_access_500m_pt_any_score',
												label: 'Whole city',
												unit_label: '% with access',
												basis_note: 'Population-weighted city result.'
											}
										]
									}
								])
					]
				: [];
			const shown = items.map((m) => ({ ...m, default_display: 'shown' }));
			return json(route, {
				items: projectMetrics ? shown.map((m) => ({ ...m, display: 'shown' })) : shown
			});
		}
		const raster = rasterResponse(route, path);
		if (raster) return raster;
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
		// The city's figures, when a scenario has them: a headline of the Overview's
		// profile, and one only the comparison lists.
		if (path === `/api/v1/projects/${FIXTURE_PROJECT_ID}/city-summary`) {
			const city = scenario.hasComputedResults === true && !scenario.hasRenderableResults;
			return json(route, {
				computed_at: city ? '2026-01-01T12:00:00Z' : null,
				figures: city
					? [
							{ slug: 'pop_pct_access_500m_pt_any_score', value: 81.3, reference: null },
							{ slug: 'city_access_to_fresh_food', value: 72.5, reference: null }
						]
					: []
			});
		}
		// An access view, for Analysis and the profile's walking maps: each destination
		// has healthcare's squares.
		const access = new RegExp(`^/api/v1/projects/${FIXTURE_PROJECT_ID}/access/(\\w+)/view$`);
		const destination = access.exec(path)?.[1];
		if (destination) {
			const byDistance = url.searchParams.get('statistic') === 'median_distance';
			const breaks = url.searchParams.getAll('breaks').map(Number);
			return json(route, {
				key: destination,
				destination,
				destination_indefinite: destination,
				unit: '% with access',
				published: {
					threshold_m: 500,
					statistic: 'share_within'
				},
				exploratory: byDistance,
				horizon_m: scenario.searchLimit ?? 2000,
				area_files: [],
				// The city's share, which the control and, on a phone, the legend say.
				groups: [{ feature_id: 'region', name: null, value: 36.1 }],
				raster_key: keyOf(HEALTHCARE.resultSetId),
				distance_raster_key: WALK_KEY,
				no_result_raster_key: NO_RESULT_KEY,
				classes: breaks.length
					? classesOf((cell) => (byDistance ? cell.walk : cell.values[HEALTHCARE.slug]), breaks)
					: null
			} satisfies components['schemas']['AccessViewResponse']);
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
		// its raster's tiles.
		const resultSet = /\/indicator-results\/([^/]+)\/values$/.exec(path)?.[1];
		if (resultSet && resultSet in GRID_RESULT_SETS) {
			const format = url.searchParams.get('format');
			if (format === 'classes') {
				const breaks = url.searchParams.getAll('breaks').map(Number);
				const slug = GRID_RESULT_SETS[resultSet];
				return json(route, {
					result_set_id: resultSet,
					indicator_slug: slug,
					grain: 'grid_cell',
					...classesOf((cell) => cell.values[slug], breaks)
				});
			}
			if (format !== 'summary')
				return json(route, { detail: 'The map reads summaries and class counts only' }, 422);
			return json(route, summaryOf(resultSet, GRID_RESULT_SETS[resultSet]));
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
