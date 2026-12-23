import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { relativeSettingsPath } from '#lib/nav/paths.js';
import * as m from '#lib/paraglide/messages.js';
import { hasText } from '#lib/stores/project/population.js';
import { SECTION_LABEL } from '#lib/settings/sections.js';

type ReadinessStatus = 'complete' | 'missing' | 'warning' | 'optional';

export type ReadinessSection = {
	slug: string;
	label: string;
	href: string;
	status: ReadinessStatus;
	severity: 'none' | 'warning';
	guidanceTitle: string;
	guidanceMessage: string;
	required: boolean;
	message: string;
};

export type SettingsGuide = {
	slug: string;
	label: string;
	href: string;
	hint: string;
};

// Config-path → settings-section guidance. Keyed by the FIRST config-path
// segment (a different key space from the section slug). A guide names its
// section, except 'Sources' for the population/OSM group, which intentionally
// differs from the sidebar label — so this stays its own table. Only the route
// is shared, via `settingsHref`. Messages, read when a guide is asked for.
type Guide = { slug: string; label: () => string; hint: () => string };

const SECTION_GUIDES: Record<string, Guide> = {
	name: { slug: 'general', label: SECTION_LABEL.general, hint: m.settings_guide_name },
	codename: { slug: 'general', label: SECTION_LABEL.general, hint: m.settings_guide_name },
	description: { slug: 'general', label: SECTION_LABEL.general, hint: m.settings_guide_other },
	country: { slug: 'general', label: SECTION_LABEL.general, hint: m.settings_guide_country },
	target_year: {
		slug: 'general',
		label: SECTION_LABEL.general,
		hint: m.settings_guide_target_year
	},
	region: { slug: 'region', label: SECTION_LABEL.region, hint: m.settings_guide_region },
	metric_crs: { slug: 'region', label: SECTION_LABEL.region, hint: m.settings_guide_metric_crs },
	default_source_crs: {
		slug: 'region',
		label: SECTION_LABEL.region,
		hint: m.settings_guide_metric_crs
	},
	// No setting of its own: the grid carries the method.
	methodology: {
		slug: 'aggregation',
		label: SECTION_LABEL.aggregation,
		hint: m.settings_guide_methodology
	},
	aggregation: {
		slug: 'aggregation',
		label: SECTION_LABEL.aggregation,
		hint: m.settings_guide_aggregation
	},
	custom_areas: {
		slug: 'aggregation',
		label: SECTION_LABEL.aggregation,
		hint: m.settings_guide_other
	},
	population: {
		slug: 'population',
		label: SECTION_LABEL.population,
		hint: m.settings_guide_sources
	},
	sources: {
		slug: 'population',
		label: m.settings_guide_sources_label,
		hint: m.settings_guide_sources
	},
	street_network: {
		slug: 'network',
		label: SECTION_LABEL.network,
		hint: m.settings_guide_street_network
	},
	sample_points: {
		slug: 'network',
		label: SECTION_LABEL.network,
		hint: m.settings_guide_street_network
	},
	indicators: {
		slug: 'indicators',
		label: SECTION_LABEL.indicators,
		hint: m.settings_guide_indicators
	},
	poi: {
		slug: 'indicators',
		label: SECTION_LABEL.indicators,
		hint: m.settings_guide_indicators
	},
	access_scores: {
		slug: 'indicators',
		label: SECTION_LABEL.indicators,
		hint: m.settings_guide_indicators
	},
	open_space: {
		slug: 'open-space',
		label: SECTION_LABEL['open-space'],
		hint: m.settings_guide_other
	},
	green_space: {
		slug: 'green-space',
		label: SECTION_LABEL['green-space'],
		hint: m.settings_guide_other
	},
	urban_heat: {
		slug: 'urban-heat',
		label: SECTION_LABEL['urban-heat'],
		hint: m.settings_guide_other
	},
	documentation: {
		slug: 'report',
		label: SECTION_LABEL.report,
		hint: m.settings_guide_other
	},
	reporting: {
		slug: 'report',
		label: SECTION_LABEL.report,
		hint: m.settings_guide_other
	}
};

function guideWithHref(g: Guide): SettingsGuide {
	return { slug: g.slug, label: g.label(), hint: g.hint(), href: relativeSettingsPath(g.slug) };
}

export function settingsGuideForConfigPath(path: string): SettingsGuide {
	const parts = path.replace(/^\//, '').split('/');
	const first = parts[0] || 'name';
	if (first === 'sources' && parts[1] === 'osm') {
		return guideWithHref({ slug: 'osm', label: SECTION_LABEL.osm, hint: m.settings_guide_osm });
	}
	if (first === 'sources' && parts[1] === 'gtfs') {
		return guideWithHref({ slug: 'gtfs', label: SECTION_LABEL.gtfs, hint: m.settings_guide_gtfs });
	}
	return guideWithHref(
		SECTION_GUIDES[first] ?? { slug: 'general', label: () => first, hint: m.settings_guide_other }
	);
}

export type ProjectReadiness = {
	sections: ReadinessSection[];
	missingRequired: ReadinessSection[];
	completedRequiredCount: number;
	requiredCount: number;
	complete: boolean;
	firstMissingHref: string;
};

function validYear(value: unknown): value is number {
	return typeof value === 'number' && Number.isInteger(value) && value >= 1900 && value <= 2100;
}

function validCountry(value: unknown): boolean {
	return typeof value === 'string' && /^[A-Z]{2}$/.test(value);
}

const VALID_GEOJSON_REGION_TYPES = new Set([
	'Polygon',
	'MultiPolygon',
	'Feature',
	'FeatureCollection',
	'GeometryCollection'
]);

/** The APPLY gate for a study area: a place also needs its resolved OSM pin,
 *  because apply rejects a bare name. Deliberately stricter than
 *  `regionPreviewable`, which only asks whether a boundary can be DRAWN — the
 *  region page uses both, one per question. */
export function regionComplete(region: ProjectDraftConfig['region'] | null | undefined): boolean {
	if (!region) return false;
	switch (region.kind) {
		case 'place':
			return hasText(region.query) && hasText(region.osm_type) && typeof region.osm_id === 'number';
		case 'bounds':
			return Array.isArray(region.bbox) && region.bbox.length === 4;
		case 'file':
			return hasText(region.path);
		case 'wkt':
			return hasText(region.wkt);
		case 'geojson': {
			const g = region.geojson;
			return (
				typeof g === 'object' &&
				g !== null &&
				typeof (g as { type?: unknown }).type === 'string' &&
				VALID_GEOJSON_REGION_TYPES.has((g as { type: string }).type)
			);
		}
		default:
			return false;
	}
}

function sourceComplete(
	source: { loader?: string; preset?: string | null; params?: unknown } | null | undefined
) {
	if (!source || !hasText(source.loader)) return false;
	if (hasText(source.preset)) return true;
	const params = source.params;
	if (!params || typeof params !== 'object') return false;
	return Object.keys(params).length > 0;
}

/** The population source is usable: the upload preset carries provenance only, so a file
 *  has to be attached; the download presets fetch at apply and need nothing more. */
function populationSourceComplete(
	source: { loader?: string; preset?: string | null; params?: unknown } | null | undefined
): boolean {
	if (!sourceComplete(source)) return false;
	if (source?.preset !== 'ghs_pop_2023a') return true;
	const params = (source.params ?? {}) as Record<string, unknown>;
	return hasText(params.source_path);
}

function gtfsStatus(config: ProjectDraftConfig): Pick<ReadinessSection, 'status' | 'message'> {
	const feeds = config.sources.gtfs ?? [];
	if (feeds.length === 0) {
		return { status: 'optional', message: m.settings_ready_gtfs_none() };
	}
	// A timetable needs its file or its catalogue feed; the days and hours are picked
	// or checked on the server (an unset day is picked from the timetables).
	const invalid = feeds.some((feed) => {
		const params = feed.params ?? {};
		return !(hasText(params.source_path) || !!params.fetch?.feed_id);
	});
	if (invalid) return { status: 'warning', message: m.settings_ready_gtfs_check() };
	return { status: 'complete', message: m.settings_ready_gtfs_done() };
}

// What a section that needs work says above its form.
const GUIDANCE: Record<string, { title: () => string; message: () => string }> = {
	general: { title: m.settings_guidance_general_title, message: m.settings_guidance_general },
	region: { title: m.settings_guidance_region_title, message: m.settings_guidance_region },
	population: {
		title: m.settings_guidance_population_title,
		message: m.settings_guidance_population
	},
	osm: { title: m.settings_guidance_osm_title, message: m.settings_guidance_osm },
	gtfs: { title: m.settings_guidance_gtfs_title, message: m.settings_guidance_gtfs },
	other: { title: m.settings_guidance_other_title, message: m.settings_guidance_other }
};

function guidanceFor(
	slug: string,
	status: ReadinessStatus
): Pick<ReadinessSection, 'guidanceTitle' | 'guidanceMessage' | 'severity'> {
	if (status === 'complete' || status === 'optional') {
		return { guidanceTitle: '', guidanceMessage: '', severity: 'none' };
	}
	const guidance = GUIDANCE[slug] ?? GUIDANCE.other;
	return {
		severity: 'warning',
		guidanceTitle: guidance.title(),
		guidanceMessage: guidance.message()
	};
}

export function getProjectReadiness(config: ProjectDraftConfig): ProjectReadiness {
	const generalComplete =
		hasText(config.name) && validCountry(config.country?.code) && validYear(config.target_year);
	const populationComplete = populationSourceComplete(config.sources.population);
	const osmComplete = sourceComplete(config.sources.osm);
	const gtfs = gtfsStatus(config);

	const baseSections: Array<
		Omit<ReadinessSection, 'guidanceTitle' | 'guidanceMessage' | 'severity' | 'href'>
	> = [
		{
			slug: 'general',
			label: SECTION_LABEL.general(),
			status: generalComplete ? 'complete' : 'missing',
			required: true,
			message: generalComplete
				? m.settings_ready_general_done()
				: m.settings_ready_general_missing()
		},
		{
			slug: 'region',
			label: SECTION_LABEL.region(),
			status: regionComplete(config.region) ? 'complete' : 'missing',
			required: true,
			message: regionComplete(config.region)
				? m.settings_ready_region_done()
				: m.settings_ready_region_missing()
		},
		{
			slug: 'population',
			label: SECTION_LABEL.population(),
			status: populationComplete ? 'complete' : 'missing',
			required: true,
			message: populationComplete
				? m.settings_ready_population_done()
				: m.settings_ready_population_missing()
		},
		{
			slug: 'osm',
			label: SECTION_LABEL.osm(),
			status: osmComplete ? 'complete' : 'missing',
			required: true,
			message: osmComplete ? m.settings_ready_osm_done() : m.settings_ready_osm_missing()
		},
		{
			slug: 'network',
			label: SECTION_LABEL.network(),
			status: 'complete',
			required: false,
			message: m.settings_ready_defaults()
		},
		{
			slug: 'gtfs',
			label: SECTION_LABEL.gtfs(),
			status: gtfs.status,
			required: false,
			message: gtfs.message
		},
		{
			slug: 'indicators',
			label: SECTION_LABEL.indicators(),
			status: 'complete',
			required: false,
			message: m.settings_ready_defaults()
		}
	];
	const sections: ReadinessSection[] = baseSections.map((section) => ({
		...section,
		href: relativeSettingsPath(section.slug),
		...guidanceFor(section.slug, section.status)
	}));

	const required = sections.filter((section) => section.required);
	const missingRequired = required.filter((section) => section.status === 'missing');
	const completedRequiredCount = required.length - missingRequired.length;

	return {
		sections,
		missingRequired,
		completedRequiredCount,
		requiredCount: required.length,
		complete: missingRequired.length === 0,
		// Relative, like every other href here — the consumer scopes it to the open
		// project. Falls back to the workspace when nothing is missing.
		firstMissingHref: missingRequired[0]?.href ?? 'analysis'
	};
}
