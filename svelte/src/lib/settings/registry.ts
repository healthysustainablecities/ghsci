import * as m from '#lib/paraglide/messages.js';

// Every setting once: where it is in the project file, what it is called, on which page
// it stands and what changes it. The pages, their "more options" and the settings only
// the project file can hold are all read from here.

/** The pages, in the order of the list. */
export const PAGES = {
	pipeline: m.settings_page_pipeline
} satisfies Record<string, () => string>;
export type PageSlug = keyof typeof PAGES;

export type Control =
	/** Its limits, and whether it can be empty, are the served schema's. */
	| { kind: 'number'; unit?: () => string; empty?: () => string }
	| { kind: 'switch' }
	| { kind: 'choice'; options: readonly { value: string; label: () => string }[] }
	/** No control: only the project file sets it, and its page says so once it does. */
	| { kind: 'file' };

export type Setting = {
	page: PageSlug;
	/** In the project file, with dots. */
	path: string;
	label: () => string;
	hint?: () => string;
	/** The results that stop being comparable away from the default. */
	affects?: () => string;
	control: Control;
	/** For a control simpler than what is stored. */
	stored?: { read: (stored: unknown) => unknown; write: (shown: unknown) => unknown };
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

export const SETTINGS = {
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
	'destination-files': inFile('pipeline', 'poi', m.setting_destinations)
} satisfies Record<string, Setting>;

export type SettingId = keyof typeof SETTINGS;

export const settingOf = (id: SettingId): Setting => SETTINGS[id];

export const settingIds = Object.keys(SETTINGS) as SettingId[];
