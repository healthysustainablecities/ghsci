// Pure codename + default-factory helpers for the project store, extracted from
// project.svelte.ts so the reactive class stays a thin coordinator. Everything
// here is pure (no reactive state, no I/O); the helpers components already took
// from #lib/stores/project.svelte are still re-exported there.

import { OSM_METADATA } from './types';
import { populationIsUpload } from './population';
import type {
	AggregationCfg,
	ProjectCreateInput,
	ProjectDraftConfig,
	StreetNetwork,
	ThresholdCfg
} from './types';

/** Exported for the store's tests — the timing assertions must advance fake
 *  timers by exactly this window, not a hardcoded copy that silently drifts. */
export const SAVE_DEBOUNCE_MS = 1000;

/** The canonical grid (Settings › Aggregation › Custom): the backend's default
 *  analysis grid (ProjectConfig.aggregation; ADR 0021). */
export const canonicalGrid = (): AggregationCfg => ({ method: 'canonical' });

/** The backend's default method (ProjectConfig.methodology): the GHSCI method. */
export const DEFAULT_METHODOLOGY = 'legacy_v0' as const;

/** The backend's default acquisition buffer around the study area, in metres
 *  (legacy GHSCI's `study_buffer`; `Region.buffer_m`). */
export const DEFAULT_REGION_BUFFER_M = 1600;

/** The backend's default grid for `aggregation.method: canonical`. */
export const DEFAULT_CANONICAL_GRID = 'g1_mollweide_100m';

/** The backend's default cell size in metres for `aggregation.method: metric_regular`. */
export const DEFAULT_FISHNET_SIZE_M = 100;

// Single source for the Threshold seed literals (not copy-pasted across editors).
/** A disabled filter threshold (off; keeps everything) — matches the backend
 *  `Threshold()` default. */
export const disabledThreshold = (): ThresholdCfg => ({
	enabled: false,
	value: null,
	on_missing: 'keep'
});

/** Legacy URL-safe codename from a display name (kept for old string callers). */
export function slugify(name: string): string {
	return (
		name
			.toLowerCase()
			.replace(/[^a-z0-9]+/g, '-')
			.replace(/^-+|-+$/g, '') || 'project'
	);
}

function codenameToken(value: string): string {
	const token = value
		.normalize('NFKD')
		.replace(/[\u0300-\u036f]/g, '')
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, '_')
		.replace(/_+/g, '_')
		.replace(/^_+|_+$/g, '');
	return token || 'project';
}

export function projectCodenameFrom(input: ProjectCreateInput): string {
	const country = input.countryCode
		.trim()
		.toLowerCase()
		.replace(/[^a-z]/g, '');
	const year = Number(input.targetYear);
	return `${country || 'xx'}_${codenameToken(input.name)}_${Number.isFinite(year) ? Math.trunc(year) : 'year'}_prj`;
}

export function normalizeCreateInput(input: ProjectCreateInput): ProjectCreateInput {
	const name = input.name.trim();
	const countryCode = input.countryCode.trim().toUpperCase();
	const targetYear = Number(input.targetYear);
	if (!name) throw new Error('Project name is required.');
	if (!/^[A-Z]{2}$/.test(countryCode)) throw new Error('Country code must be two letters.');
	if (!Number.isInteger(targetYear) || targetYear < 1900 || targetYear > 2100) {
		throw new Error('Target year must be a whole year between 1900 and 2100.');
	}
	return {
		name,
		countryCode,
		targetYear,
		description: input.description?.trim() ?? '',
		...(input.region ? { region: input.region } : {})
	};
}

/** Universal source defaults shared by every seed config: a bundled population
 *  auto-fetch preset + a download-mode OSM source. OSM is mandatory (44 of 45 indicators
 *  need it); `aoi_bbox` is NOT set here — OsmLoader derives it from the region
 *  at apply. */
function defaultDraftSources(): ProjectDraftConfig['sources'] {
	return {
		population: {
			loader: 'raster_grid_loader',
			preset: 'ghsl_ghs_pop_r2023a',
			params: { fetch: { provider: 'ghsl' } }
		},
		osm: {
			loader: 'osm_loader',
			preset: null,
			params: { osm_extract_source: 'Geofabrik' },
			metadata: OSM_METADATA
		}
	};
}

/** The population source a NEW project starts with: WorldPop, while the GHSL
 *  server is down (JRC's notice, December 2026: until 3 January 2027). Seeded by
 *  `create()` alone, never by `defaultProjectDraft()`, which also fills the gaps
 *  of stored drafts and would switch their dataset. */
export function newProjectPopulation(): ProjectDraftConfig['sources']['population'] {
	return {
		loader: 'raster_grid_loader',
		preset: 'worldpop_r2025a',
		params: { fetch: { provider: 'worldpop', variant: 'constrained' } }
	};
}

/** Backend defaults mirrored once — the editor's toggle-restore and seed
 *  logic reuse these instead of re-stating the literals. */
export const DEFAULT_INTERSECTION_TOLERANCE_M = 12.0;

/** Default street-network settings (GHSCI pedestrian, published methodology;
 *  standard simplified routable graph). */
export function defaultStreetNetwork(): StreetNetwork {
	return {
		profile: 'ghsci_pedestrian',
		pedestrian_sample_model: 'network',
		simplify: true,
		retain_all: false,
		connection_threshold: null,
		intersection_count_tolerance_m: DEFAULT_INTERSECTION_TOLERANCE_M
	};
}

/** Backend-matching sample-point settings. */
export function defaultSamplePoints(): NonNullable<ProjectDraftConfig['sample_points']> {
	return {
		interval_m: 30.0,
		clip_to_grid_cells: false,
		dedup_coincident: false,
		// Off, like every other ingestion filter: accessibility is a property
		// of location. `defaultsContract.test.ts` pins this against the backend.
		origin_pop_threshold: disabledThreshold()
	};
}

type GridMethod = NonNullable<AggregationCfg['method']>;

/** The grid a NEW project starts on: Standard, legacy GHSCI's, so that it continues
 *  the published figures. Change this line to move the default ('canonical' is
 *  Custom). Existing projects store their own grid, method and filters, so they stay. */
export const NEW_PROJECT_GRID: 'legacy_grid' | 'canonical' = 'legacy_grid';

/** The method a grid runs: legacy GHSCI's figures need its own grid. */
export const gridMethodology = (grid: GridMethod): 'legacy_v4_16' | 'legacy_v0' =>
	grid === 'legacy_grid' ? 'legacy_v4_16' : 'legacy_v0';

/** The sample points a grid's method leaves out: legacy GHSCI drops those outside its
 *  cells, in open space and where nobody lives. Any other grid keeps them all. */
export function gridFilters(grid: GridMethod) {
	const legacy = grid === 'legacy_grid';
	return {
		clip_to_grid_cells: legacy,
		exclude_open_space: legacy,
		origin_pop_threshold: legacy
			? { enabled: true, value: 1, on_missing: 'drop' as const }
			: disabledThreshold()
	};
}

function applyGridFilters(cfg: ProjectDraftConfig, grid: GridMethod): void {
	cfg.sample_points = { ...(cfg.sample_points ?? defaultSamplePoints()), ...gridFilters(grid) };
}

/** Put a project on `grid`, with everything that goes with it. The section is replaced:
 *  the backend refuses a key of another grid. */
export function applyGrid(cfg: ProjectDraftConfig, grid: GridMethod): void {
	cfg.aggregation = { method: grid };
	cfg.methodology = gridMethodology(grid);
	applyGridFilters(cfg, grid);
}

/** Backend-matching defaults for the accessibility-pipeline sections, so a new
 *  project's draft serialises them explicitly (= prior dict-default behaviour). */
function defaultAccessPipeline(): Pick<ProjectDraftConfig, 'sample_points' | 'indicators' | 'poi'> {
	return {
		sample_points: defaultSamplePoints(),
		// Empty per-indicator config = every indicator on its published defaults.
		indicators: { overrides: {}, display: {} },
		// open_space is omitted here: the Open space settings page seeds its
		// threshold on visit (off by default), matching the backend default.
		poi: { who_destinations_path: null, layer2_overlay_path: null, id_presets_dir: null }
	};
}

/** A NEW project: neutral identity (overwritten by create()'s name), region
 *  left blank (the user defines the study area), but the universal source
 *  defaults pre-filled so only the project-specific parts need attention. */
export function defaultProjectDraft(): ProjectDraftConfig {
	return {
		name: 'Untitled project',
		codename: 'untitled-project',
		description: '',
		target_year: 2026,
		country: null,
		metric_crs: null,
		region: { kind: 'place' },
		sources: defaultDraftSources(),
		street_network: defaultStreetNetwork(),
		...defaultAccessPipeline()
	};
}

/** Every analysis option back to its default, on every settings page, on the grid a new
 *  project starts on (`NEW_PROJECT_GRID`). What describes the study stays: name,
 *  description, year, country, study area (its buffer goes back to the default),
 *  map projection, data sources and destination files. A project whose population
 *  raster is an upload keeps its grid and method too, with that grid's filters: the
 *  canonical grid only accepts GHS-POP-like rasters, so an upload could fail on the
 *  next run. */
export function restoreDefaultSettings(cfg: ProjectDraftConfig): void {
	const fresh = defaultProjectDraft();
	cfg.street_network = fresh.street_network;
	cfg.sample_points = fresh.sample_points;
	if (populationIsUpload(cfg.sources.population))
		applyGridFilters(cfg, (cfg.aggregation ?? canonicalGrid()).method ?? 'canonical');
	else applyGrid(cfg, NEW_PROJECT_GRID);
	cfg.indicators = fresh.indicators;
	// Defaults that live in the backend: an absent key is the default.
	delete cfg.region.buffer_m;
	delete cfg.population;
	delete cfg.open_space;
	delete cfg.green_space;
	delete cfg.urban_heat;
	delete cfg.access_scores;
	// The timetables stay; their days and hours go back to picked and the method's.
	for (const feed of cfg.sources.gtfs ?? []) {
		delete feed.params.time_window;
		delete feed.params.representative_date;
		delete feed.params.date_range;
		delete feed.params.service_days;
	}
}
