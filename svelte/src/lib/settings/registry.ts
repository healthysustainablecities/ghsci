import { settingsHref } from '#lib/nav/paths.js';
import * as m from '#lib/paraglide/messages.js';
import { DAY_KEYS, type GtfsSource } from '#lib/stores/project/types.js';

// Every setting once: where it is in the project file, what it is called, on which page
// it stands and what changes it. The pages, their "more options" and the settings only
// the project file can hold are all read from here.

/** The pages, in the order of the list. */
export const PAGES = {
	project: m.settings_page_project,
	'study-area': m.settings_page_study_area,
	'data-sources': m.settings_page_data_sources,
	pipeline: m.settings_page_pipeline,
	indicators: m.settings_page_indicators,
	report: m.settings_page_report,
	reset: m.settings_page_reset
} satisfies Record<string, () => string>;
export type PageSlug = keyof typeof PAGES;

export type Control =
	/** Its limits, and whether it can be empty, are the served schema's. */
	| { kind: 'number'; unit?: () => string; empty?: () => string }
	/** `check` says why a text cannot be used, or null. */
	| {
			kind: 'text';
			rows?: number;
			empty?: () => string;
			check?: (text: string) => string | null;
	  }
	| { kind: 'switch' }
	| { kind: 'choice'; options: readonly { value: string; label: () => string }[] }
	/** One its page draws. */
	| { kind: 'own' }
	/** Several under one name, which its page draws. */
	| { kind: 'group' }
	/** No control: only the project file sets it, and its page says so once it does. */
	| { kind: 'file' };

export type Setting = {
	page: PageSlug;
	/** In the project file, with dots. */
	path: string;
	label: () => string;
	hint?: () => string;
	/** An explanation behind an info button, where `hint` is always on the page. */
	about?: () => string;
	/** The results that stop being comparable away from the default. */
	affects?: () => string;
	control: Control;
	/** What the study is about, not how it is measured: no default, so nothing to reset. */
	given?: true;
	/** For a control simpler than what is stored. */
	stored?: { read: (stored: unknown) => unknown; write?: (shown: unknown) => unknown };
};

type StoredThreshold = { enabled?: boolean; value?: number | null } | null | undefined;

/** A minimum, 0 for none, of the stored switch and value. */
const threshold: Setting['stored'] = {
	read: (stored) => {
		const at = stored as StoredThreshold;
		return at?.enabled ? (at.value ?? 0) : 0;
	},
	write: (shown) => {
		const on = Number(shown) > 0;
		return { enabled: on, value: on ? shown : null, on_missing: 'keep' };
	}
};

/** 0 for a stored nothing. */
const zeroIsNone: Setting['stored'] = {
	read: (stored) => stored ?? 0,
	write: (shown) => shown || null
};

const inFile = (page: PageSlug, path: string, label: () => string): Setting => ({
	page,
	path,
	label,
	control: { kind: 'file' }
});

/** The days and hours of the timetables, of all that is stored of them. */
const daysAndHours: Setting['stored'] = {
	read: (stored) =>
		((stored ?? []) as GtfsSource[]).map(({ params }) =>
			Object.fromEntries(DAY_KEYS.map((key) => [key, params[key]]))
		)
};

const given = (
	page: PageSlug,
	path: string,
	label: () => string,
	control: Control,
	hint?: () => string
): Setting => ({ page, path, label, control, hint, given: true });

const named = (typed: string): string | null => (typed.trim() ? null : m.setting_name_missing());

/** `32632` or `epsg:32632` as `EPSG:32632`; null for anything else. */
const crsCode = (typed: string): string | null =>
	/^(?:EPSG:)?(\d{4,6})$/i.exec(typed.trim())?.[1].replace(/^/, 'EPSG:') ?? null;
const projected = (typed: string): string | null =>
	!typed.trim() || crsCode(typed) ? null : m.region_projection_invalid();

const group: Control = { kind: 'group' };
const own: Control = { kind: 'own' };
const text = (options: Partial<Extract<Control, { kind: 'text' }>> = {}): Control => ({
	kind: 'text',
	...options
});

export const SETTINGS = {
	name: given('project', 'name', m.setting_name, text({ check: named }), m.setting_name_hint),
	description: given('project', 'description', m.setting_description, text({ rows: 3 })),
	country: given('project', 'country', m.setting_country, own, m.setting_country_hint),
	'target-year': given(
		'project',
		'target_year',
		m.setting_target_year,
		{ kind: 'number' },
		m.setting_target_year_hint
	),
	boundary: given('study-area', 'region', m.setting_boundary, group),
	buffer: {
		page: 'study-area',
		path: 'region.buffer_m',
		label: m.setting_buffer,
		hint: m.setting_buffer_hint,
		control: { kind: 'number', unit: m.setting_unit_m }
	},
	'results-by': given('study-area', 'custom_areas.report_by_areas', m.setting_results_by, group),
	'own-areas': given('study-area', 'custom_areas', m.setting_own_areas, own),
	grid: {
		page: 'study-area',
		path: 'aggregation',
		label: m.setting_grid,
		hint: m.setting_grid_hint,
		affects: m.settings_results_all,
		control: own
	},
	projection: {
		...given(
			'study-area',
			'metric_crs',
			m.setting_projection,
			text({ empty: m.setting_automatic, check: projected })
		),
		stored: {
			read: (stored) => (stored as { id: string } | null | undefined)?.id ?? '',
			write: (shown) => {
				const id = crsCode((shown as string) ?? '');
				return id ? { id } : null;
			}
		}
	},
	'projection-error': {
		page: 'study-area',
		path: 'metric_crs.accept_distortion',
		label: m.setting_projection_error,
		about: m.setting_projection_error_hint,
		control: { kind: 'switch' }
	},
	methodology: inFile('study-area', 'methodology', m.setting_methodology),
	'file-projection': inFile('study-area', 'default_source_crs', m.setting_file_projection),
	population: given('data-sources', 'sources.population', m.setting_population, group),
	streets: given('data-sources', 'sources.osm', m.setting_osm, group, m.setting_osm_hint),
	'streets-site': inFile(
		'data-sources',
		'sources.osm.params.osm_extract_source',
		m.setting_osm_site
	),
	timetables: given(
		'data-sources',
		'sources.gtfs',
		m.setting_timetables,
		group,
		m.setting_timetables_hint
	),
	'timetable-days': {
		page: 'data-sources',
		path: 'sources.gtfs',
		label: m.gtfs_day_and_hours,
		control: group,
		stored: daysAndHours
	},
	'min-open-space': {
		page: 'pipeline',
		path: 'open_space.threshold',
		label: m.setting_min_open_space,
		hint: m.setting_min_open_space_hint,
		affects: m.settings_results_open_space,
		control: { kind: 'number', unit: m.setting_unit_ha },
		stored: threshold
	},
	'sample-spacing': {
		page: 'pipeline',
		path: 'sample_points.interval_m',
		label: m.setting_spacing,
		hint: m.setting_spacing_hint,
		affects: m.settings_results_access,
		control: { kind: 'number', unit: m.setting_unit_m }
	},
	'search-distance': {
		page: 'pipeline',
		path: 'access_scores.search_limit_m',
		label: m.setting_search_limit,
		hint: m.setting_search_limit_hint,
		control: { kind: 'number', unit: m.setting_unit_m }
	},
	'intersection-radius': {
		page: 'pipeline',
		path: 'street_network.intersection_count_tolerance_m',
		label: m.setting_intersections,
		hint: m.setting_intersections_hint,
		affects: m.settings_results_walkability,
		control: { kind: 'number', unit: m.setting_unit_m },
		stored: zeroIsNone
	},
	'greenness-threshold': {
		page: 'pipeline',
		path: 'green_space.ndvi_threshold',
		label: m.setting_ndvi,
		hint: m.setting_ndvi_hint,
		affects: m.settings_results_green,
		control: { kind: 'number' }
	},
	'image-year': {
		page: 'pipeline',
		path: 'green_space.year',
		label: m.setting_image_year,
		hint: m.setting_image_year_hint,
		control: { kind: 'number', empty: m.setting_automatic }
	},
	'green-images': {
		page: 'pipeline',
		path: 'green_space.method',
		label: m.setting_images,
		affects: m.settings_results_green,
		control: {
			kind: 'choice',
			options: [
				{ value: 'legacy_ee', label: m.setting_images_ee },
				{ value: 'legacy_ee_scl', label: m.setting_images_ee_clouds },
				{ value: 'reviewed', label: m.setting_images_open }
			]
		}
	},
	'cloud-cover': {
		page: 'pipeline',
		path: 'green_space.max_scene_cloud_pct',
		label: m.setting_cloud,
		hint: m.setting_cloud_hint,
		affects: m.settings_results_green,
		control: { kind: 'number', unit: () => '%' }
	},
	'hot-season': {
		page: 'pipeline',
		path: 'urban_heat.year',
		label: m.setting_season,
		hint: m.setting_season_hint,
		control: { kind: 'number', empty: m.setting_automatic }
	},
	'heat-images': {
		page: 'pipeline',
		path: 'urban_heat.method',
		label: m.setting_images,
		affects: m.settings_results_heat,
		control: {
			kind: 'choice',
			options: [
				{ value: 'legacy_ee', label: m.setting_images_ee },
				{ value: 'legacy_open', label: m.setting_images_open }
			]
		}
	},
	'travel-mode': inFile('pipeline', 'street_network.profile', m.setting_travel_mode),
	'simplify-streets': inFile('pipeline', 'street_network.simplify', m.setting_simplify),
	'unconnected-streets': inFile('pipeline', 'street_network.retain_all', m.setting_retain_all),
	'smallest-part': inFile(
		'pipeline',
		'street_network.connection_threshold',
		m.setting_smallest_part
	),
	'point-per-cell': inFile(
		'pipeline',
		'street_network.pedestrian_sample_model',
		m.setting_sample_model
	),
	'points-outside-grid': inFile('pipeline', 'sample_points.clip_to_grid_cells', m.setting_clip),
	'points-in-parks': inFile('pipeline', 'sample_points.exclude_open_space', m.setting_points_parks),
	'points-few-people': inFile(
		'pipeline',
		'sample_points.origin_pop_threshold',
		m.setting_points_people
	),
	'indicator-parameters': inFile('pipeline', 'indicators.overrides', m.setting_overrides),
	'destination-files': inFile('pipeline', 'poi', m.setting_destinations),
	shown: {
		page: 'indicators',
		path: 'indicators.display',
		label: m.setting_shown,
		hint: m.indicators_shown_hint,
		control: group
	},
	'report-made': {
		page: 'report',
		path: 'reporting.templates',
		label: m.setting_report_made,
		control: { kind: 'switch' },
		stored: {
			read: (stored) => ((stored ?? ['spatial']) as string[]).includes('spatial'),
			write: (shown) => (shown ? ['spatial'] : [])
		}
	},
	'report-languages': given(
		'report',
		'reporting.languages',
		m.setting_report_languages,
		group,
		m.setting_report_languages_hint
	),
	'report-text': given(
		'report',
		'reporting.languages',
		m.report_settings_text,
		group,
		m.report_settings_text_hint
	),
	'report-authors': {
		...given(
			'report',
			'documentation.authors',
			m.report_settings_authors,
			text({ rows: 3 }),
			m.report_settings_authors_hint
		),
		stored: {
			read: (stored) => ((stored ?? []) as string[]).join('\n'),
			write: (shown) =>
				(shown as string)
					.split('\n')
					.map((line) => line.trim())
					.filter(Boolean)
		}
	},
	'report-doi': given(
		'report',
		'reporting.doi',
		m.report_settings_doi,
		text(),
		m.report_settings_doi_hint
	),
	'report-final': given(
		'report',
		'reporting.publication_ready',
		m.setting_report_final,
		{ kind: 'switch' },
		m.setting_report_final_hint
	),
	'report-photos': given(
		'report',
		'reporting',
		m.report_settings_photos,
		group,
		m.report_settings_photos_hint
	),
	'report-boundaries': given(
		'report',
		'reporting.boundary_layers',
		m.setting_report_boundaries,
		group,
		m.setting_report_boundaries_hint
	)
} satisfies Record<string, Setting>;

export type SettingId = keyof typeof SETTINGS;

export const settingOf = (id: SettingId): Setting => SETTINGS[id];

export const settingIds = Object.keys(SETTINGS) as SettingId[];

/** The setting a place in the project file belongs to: `/open_space/threshold/value`, or
 *  the same with dots. */
export function settingForPath(path: string): SettingId | null {
	const asked = path.replace(/^\//, '').replaceAll('/', '.');
	const alias = asked === 'codename' ? 'name' : asked;
	const holding = settingIds.filter((id) => `${alias}.`.startsWith(`${SETTINGS[id].path}.`));
	const deepest = Math.max(...holding.map((id) => SETTINGS[id].path.length));
	return (
		holding.find((id) => SETTINGS[id].path.length === deepest) ??
		settingIds.find((id) => SETTINGS[id].path.startsWith(`${alias}.`)) ??
		null
	);
}

/** Its row on its page. */
export const settingLink = (projectId: string, id: SettingId): string =>
	`${settingsHref(projectId, SETTINGS[id].page)}#${id}`;
