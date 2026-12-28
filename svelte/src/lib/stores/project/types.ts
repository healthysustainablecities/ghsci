// Config TYPE definitions for the project store's draft document, extracted from
// project.svelte.ts so the reactive class file stays focused on coordination.
// Re-exported wholesale from #lib/stores/project.svelte so existing consumers'
// imports are unchanged.

/** Outcome of opening/creating a project. A discriminated union so callers can
 *  branch on success (close the selector) vs. failure (keep it open + show why)
 *  instead of guessing from swallowed errors. */
export type ProjectOpenResult =
	| { ok: true }
	/** `unsaved`: the open project has settings the server did not take. They are lost by
	 *  leaving it, so it stays open until the person gives them up (`reload`). */
	| { ok: false; message: string; unsaved?: boolean };

// The current project's draft config — a single runes-backed document, authored
// incrementally (general + region now; population/OSM later). It is a
// *partial draft*: persisted permissively to the backend via `PUT …/draft`
// and only validated as a complete ProjectConfig at apply. See
// docs/architecture/04_CONFIGURATION_MANAGEMENT.md "Draft vs snapshot".
//
// Persistence:
//   - backend draft → source of truth (survives reload / other machines)
//   - localStorage  → offline cache (instant paint) + a pointer to the
//                     current project id (resume-on-open)
// Writes ship the whole document (PUT-replace); last-write-wins is fine at
// single-user/single-machine scale (the upgrade is RFC 7386 merge-patch).
//
// A `type` (not `interface`) so it gets TypeScript's implicit index signature
// and stays assignable to the generated `DraftBody` request type (`{ name,
// codename } & { [key: string]: unknown }`) without casts.
export type ProjectDraftConfig = {
	name: string;
	codename: string;
	description: string;
	target_year: number;
	// Science version (backend ProjectConfig.methodology; legacy_v0 = the
	// default, the GHSCI method; legacy_v4_16 = legacy GHSCI 4.16, for parity).
	// No setting of its own: the Aggregation editor's grid choice writes it
	// (legacy GHSCI's grid = legacy_v4_16) and gates plain raster pixels on it.
	methodology?: 'legacy_v0' | 'legacy_v4_16';
	country?: {
		code: string;
	} | null;
	metric_crs?: {
		id: string;
	} | null;
	// How a file without CRS metadata is read (backend ProjectConfig.default_source_crs).
	// No setting of its own here; carried so previews read files as the run does.
	default_source_crs?: {
		id: string;
	} | null;
	region: {
		kind: 'bounds' | 'place' | 'wkt' | 'geojson' | 'file';
		// Acquisition buffer in metres (edge-effect mitigation; default 1600 =
		// legacy, 0 = none). A region property — applies to every kind, and the
		// backend reads it from here for both the preview halo and apply.
		buffer_m?: number;
		bbox?: [number, number, number, number];
		query?: string;
		// Place kind: the resolved OSM boundary identity. Apply REQUIRES this pin
		// (both set) so a `kind="place"` region is reproducible; the region editor
		// fills it on Update via the place-resolve geocode. `which_result` is an
		// optional 1-based disambiguator among ranked geocoder matches.
		osm_type?: 'node' | 'way' | 'relation';
		osm_id?: number;
		which_result?: number;
		wkt?: string;
		crs?: string;
		geojson?: unknown;
		country_code?: string;
		// Boundary-file kind: the uploaded file's server path. CRS comes from the
		// file itself / project config — not set per-region here.
		path?: string;
		// Provenance/UI only (not forwarded to the loader): the human filename the
		// user uploaded and its size, so the editor can re-show them after a tab
		// switch and the snapshot records which file backs the region.
		original_filename?: string;
		size_bytes?: number;
	};
	sources: {
		population: {
			loader: string;
			preset: string | null;
			params: Record<string, unknown>;
		};
		// OSM is mandatory for apply. The editor can temporarily clear/reseed it
		// while switching modes; `params` carries ONLY OsmLoaderParams fields (the
		// loader is extra="forbid"). `aoi_bbox` is deliberately NOT set here —
		// OsmLoader derives it from the region at apply.
		osm?: OsmSource | null;
		// Public transport (optional). Zero or more GTFS timetables; the backend
		// merges them and applies one shared analysis window. Absent/empty = no
		// transit layer or transit-access indicators. See TimetablesEditor.
		gtfs?: GtfsSource[];
	};
	// How the routable street network is built from OSM (travel-mode profile +
	// topology). Top-level, typed section — replaces the former
	// sources.network_overrides dict. Omitted = walking defaults.
	street_network?: StreetNetwork;
	// Accessibility-pipeline sections (typed; replace the former
	// sources.*_overrides dicts). Omitted = backend defaults. No dedicated
	// editor yet — advanced knobs, edited via YAML; kept here so drafts
	// round-trip losslessly.
	sample_points?: SamplePointsCfg;
	access_scores?: AccessScoresCfg;
	indicators?: IndicatorsCfg;
	poi?: PoiCfg;
	open_space?: OpenSpaceCfg;
	green_space?: GreenSpaceCfg;
	// The user's own polygons (backend CustomAreasConfig). Edited by the Custom
	// areas settings page; absent = none.
	custom_areas?: CustomAreasCfg;
	urban_heat?: Record<string, unknown>;
	population?: PopulationCfg;
	// The analysis lattice results report on (backend AggregationConfig — a
	// discriminated union on `method`). Edited by the Aggregation settings page.
	aggregation?: AggregationCfg;
	// The PDF report (backend ReportingConfig) and who wrote the study (its
	// authors are the report's). Edited by the Report settings page; absent =
	// the backend defaults (the spatial report, in English). A new project's
	// report starts in its creator's language (`projectStore.create`).
	reporting?: ReportingCfg;
	documentation?: DocumentationCfg;
};

// Internal helper types for ProjectDraftConfig's sections. Only StreetNetwork
// (and its unions) are exported — StreetNetworkEditor consumes them; the rest
// have no external consumers.
type NetworkProfile = 'ghsci_pedestrian' | 'walking' | 'cycling' | 'driving';
type PedestrianSampleModel = 'network' | 'grid';

export interface ThresholdCfg {
	enabled: boolean;
	value: number | null;
	on_missing?: 'keep' | 'drop';
}

interface SamplePointsCfg {
	interval_m: number;
	clip_to_grid_cells: boolean;
	dedup_coincident?: boolean;
	exclude_open_space?: boolean;
	origin_pop_threshold?: ThresholdCfg;
}

interface OpenSpaceCfg {
	threshold?: ThresholdCfg;
}

// Green space from Sentinel-2 imagery (settings.green_space.GreenSpaceConfig).
interface GreenSpaceCfg {
	year?: number | null;
	ndvi_threshold?: number;
	max_scene_cloud_pct?: number;
}

// One uploaded file of polygons (settings.custom_areas.CustomAreasConfig).
// `report_by_areas`: results are shown by these areas, not the grid (absent in older
// drafts, which reads as false; the file's indicators run either way). `layer`,
// `where`, `source_crs`: the file options a boundary file has (RegionFromFile).
interface CustomAreasCfg {
	path: string;
	original_filename?: string | null;
	name_column?: string | null;
	report_by_areas?: boolean;
	layer?: string | null;
	where?: string | null;
	source_crs?: string | null;
}

// Project-level access-score method, seeded under per-slug indicator
// overrides on the backend (settings.accessibility.AccessScoresConfig).
interface AccessScoresCfg {
	scoring?: 'binary' | 'soft_threshold' | null;
	slope?: number | null;
	search_limit_m?: number;
}

// Population VALUE knobs (the dataset SOURCE is `sources.population`; the
// lattice is the top-level `aggregation` section). Mirrors backend
// PopulationConfig.
interface PopulationCfg {
	round_value?: boolean;
	threshold?: ThresholdCfg;
}

// The analysis lattice (backend settings.aggregation.AggregationConfig).
// Loosely typed on purpose — a draft mid-edit may carry a partial variant;
// the backend union validates for real at apply. `method` values are the
// legacy grid_method strings, so stored drafts migrate by key moves alone.
export interface AggregationCfg {
	method?: 'legacy_grid' | 'raster_pixels' | 'metric_regular' | 'canonical';
	grid_size_m?: number | null;
	grid_crs?: string | null;
	active_grid_name?: string | null;
	/** legacy_grid only: cell size in metres (legacy GHSCI's is 100). */
	cell_size_m?: number | null;
	/** raster_pixels only: resample to legacy GHSCI's grid of this cell size (m). */
	resample_m?: number | null;
}
// The report's settings (backend settings.reporting). Text left out falls back
// to the report's standard wording in that language.
export interface ReportImageCfg {
	path: string;
	credit?: string;
	description?: string;
}
export type ReportTextField =
	| 'name'
	| 'country'
	| 'summary_spatial'
	| 'city_context'
	| 'demographics_and_health_equity'
	| 'environmental_disaster_context'
	| 'additional_context';
export type ReportLanguageCfg = Partial<Record<ReportTextField, string | null>>;
export type BoundaryLayerKind = 'administrative' | 'urban';
export interface BoundaryLayerCfg {
	path: string;
	where?: string | null;
	source: string;
	citation?: string;
}
export interface ReportingCfg {
	templates?: 'spatial'[];
	languages?: Record<string, ReportLanguageCfg>;
	publication_ready?: boolean;
	example?: boolean;
	doi?: string | null;
	cover_image?: ReportImageCfg | null;
	introduction_image?: ReportImageCfg | null;
	boundary_citation?: string;
	boundary_layers?: Partial<Record<BoundaryLayerKind, BoundaryLayerCfg>>;
}
// Backend ProjectDocumentation; only the authors have an editor (Report page).
interface DocumentationCfg {
	authors?: string[];
	contact_name?: string | null;
	contact_email?: string | null;
	contact_position?: string | null;
	project_url?: string | null;
}

// Per-indicator method/parameter config (mirrors backend
// ``project_config.indicators`` / IndicatorSettings). overrides: {slug: {param:
// value}} validated against each indicator's schema at apply; disabled: slugs to
// skip computing (one unified set; no legacy variants).
export interface IndicatorsCfg {
	overrides: Record<string, Record<string, unknown>>;
	/** Per published metric, a choice that differs from the code default:
	 *  `shown` / `hidden` (Analysis lists it or not) or `off` (not computed). */
	display: Record<string, 'shown' | 'hidden' | 'off'>;
}
interface PoiCfg {
	who_destinations_path: string | null;
	layer2_overlay_path: string | null;
	id_presets_dir: string | null;
}

export interface StreetNetwork {
	profile: NetworkProfile;
	pedestrian_sample_model: PedestrianSampleModel;
	simplify: boolean;
	retain_all: boolean;
	connection_threshold: number | null;
	// Consolidation tolerance (m) for intersection COUNTING (density/covariate
	// indicators); null = count every degree>=3 node. Never touches routing.
	intersection_count_tolerance_m: number | null;
}

export type OsmExtractSource = 'any' | 'Geofabrik' | 'BBBike' | 'OSMfr';

export interface OsmMetadata {
	title: string;
	attribution: string;
	license: string;
	citations: string[];
	// For an uploaded .pbf, the original filename — persisted as provenance so the
	// upload field can re-show which file backs the source after a reload (OSM
	// loader params are extra="forbid", so this rides on the source metadata).
	short_name?: string;
}

// OSM provenance is fixed and universal, so the UI supplies it as a constant.
// Required because `SourceSelection` rejects a preset-less source without
// metadata (title/attribution/license/citations) — without this an OSM source
// authored in the UI fails validation at apply. MUST mirror the backend
// canonical `OSM_DATASET_METADATA` (src/ghsci/settings/metadata.py), which the
// resolver fallback + test factory share.
export const OSM_METADATA: OsmMetadata = {
	title: 'OpenStreetMap',
	attribution: '© OpenStreetMap contributors',
	license: 'ODbL',
	citations: ['OpenStreetMap']
};

export interface OsmSource {
	loader: string;
	preset?: string | null;
	params: {
		// Upload mode: the server path of the uploaded .pbf.
		source_path?: string;
		// Download mode: which extract provider to auto-fetch from.
		osm_extract_source?: OsmExtractSource;
	};
	metadata: OsmMetadata;
}

// One GTFS feed's provenance. Mirrors the `DatasetMetadata` subset apply accepts
// for a preset-less (custom) source — `SourceSelection` requires title +
// attribution + license + at least one citation. Unlike OSM there's no universal
// constant: transit provenance is per-operator, supplied per feed by the user.
export interface GtfsMetadata {
	title: string;
	attribution: string;
	license: string;
	citations: string[];
	// The original uploaded filename — persisted so the upload field re-shows
	// which file backs the feed after a reload (GtfsLoaderParams is extra="forbid",
	// so this rides on the source metadata).
	short_name?: string;
}

// One GTFS feed source selection: an uploaded file (`source_path`) or a catalogue
// feed (`fetch`). With no `representative_date` the days are picked from the
// timetables at apply; days stated alike on every feed are shared, and a feed
// may have its own when the timetables share no week.
export interface GtfsSource {
	loader: string;
	preset?: string | null;
	params: {
		source_path?: string;
		representative_date?: string;
		// A TCQSM preset name, or an explicit `{start, end}` band. Structural union —
		// see `TimeWindow` in `#lib/api/gtfs.js` (kept as an inline shape here to avoid a
		// store<->api import cycle, same reason `fetch.provider` is a bare string).
		time_window?: string | { start: string; end: string };
		// End-exclusive YYYYMMDD span; headway is averaged over its service days.
		date_range?: [string, string];
		// Which weekdays `date_range` counts. Omitted = the days `time_window` implies.
		service_days?: string[];
		route_types?: number[] | null;
		agency_ids?: string[] | null;
		interpolate_stop_times?: boolean;
		// A catalogue feed, downloaded from the URL the server finds for it, or a
		// pasted link (`provider: 'url'`) with its `url`. `dataset_id` names one
		// Mobility Database copy; without it the feed is the latest copy. Which copy
		// of a latest feed or a link a project reads is its source pin's to say (the
		// runner keeps it; "Check for source updates" moves it), not the settings'.
		fetch?: {
			provider: string;
			feed_id: string;
			dataset_id?: string;
			url?: string;
		};
	};
	metadata: GtfsMetadata;
}

export type ProjectCreateInput = {
	name: string;
	countryCode: string;
	targetYear: number | string;
	description?: string;
	/** The study area, when the place was picked at creation (pinned, with its
	 *  country). Without one the project starts with only its country. */
	region?: ProjectDraftConfig['region'];
};
