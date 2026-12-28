import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { relativeSettingsPath } from '#lib/nav/paths.js';
import * as m from '#lib/paraglide/messages.js';
import { hasText } from '#lib/stores/project/population.js';
import { SECTION_LABEL } from '#lib/settings/sections.js';

type SectionSlug = keyof typeof SECTION_LABEL;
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

type SettingsGuide = {
	slug: string;
	label: string;
	href: string;
	hint: string;
};

// The section that holds each top-level config key, and what to do there.
const SECTION_GUIDES: Record<string, [slug: SectionSlug, hint: () => string]> = {
	name: ['general', m.settings_guide_name],
	codename: ['general', m.settings_guide_name],
	description: ['general', m.settings_guide_other],
	country: ['general', m.settings_guide_country],
	target_year: ['general', m.settings_guide_target_year],
	region: ['region', m.settings_guide_region],
	metric_crs: ['region', m.settings_guide_metric_crs],
	default_source_crs: ['region', m.settings_guide_metric_crs],
	// No setting of its own: the grid carries the method.
	methodology: ['aggregation', m.settings_guide_methodology],
	aggregation: ['aggregation', m.settings_guide_aggregation],
	custom_areas: ['aggregation', m.settings_guide_other],
	population: ['population', m.settings_guide_sources],
	street_network: ['network', m.settings_guide_street_network],
	sample_points: ['network', m.settings_guide_street_network],
	indicators: ['indicators', m.settings_guide_indicators],
	poi: ['indicators', m.settings_guide_indicators],
	access_scores: ['indicators', m.settings_guide_indicators],
	open_space: ['open-space', m.settings_guide_other],
	green_space: ['green-space', m.settings_guide_other],
	urban_heat: ['urban-heat', m.settings_guide_other],
	documentation: ['report', m.settings_guide_other],
	reporting: ['report', m.settings_guide_other]
};

export function settingsGuideForConfigPath(path: string): SettingsGuide {
	const [first = '', second] = path.replace(/^\//, '').split('/');
	const guide = (slug: SectionSlug, hint: () => string, label: string = SECTION_LABEL[slug]()) => ({
		slug,
		label,
		hint: hint(),
		href: relativeSettingsPath(slug)
	});
	if (first === 'sources') {
		if (second === 'osm') return guide('osm', m.settings_guide_osm);
		if (second === 'gtfs') return guide('gtfs', m.settings_guide_gtfs);
		// Both mandatory sources at once, so not the Population page's own name.
		return guide('population', m.settings_guide_sources, m.settings_guide_sources_label());
	}
	const known = SECTION_GUIDES[first || 'name'];
	return known ? guide(...known) : guide('general', m.settings_guide_other, first);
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

type Source = { loader?: string; preset?: string | null; params?: unknown } | null | undefined;

function sourceComplete(source: Source): boolean {
	if (!source || !hasText(source.loader)) return false;
	if (hasText(source.preset)) return true;
	const { params } = source;
	return !!params && typeof params === 'object' && Object.keys(params).length > 0;
}

/** The population source is usable: the upload preset carries provenance only, so a file
 *  has to be attached; the download presets fetch at apply and need nothing more. */
function populationSourceComplete(source: Source): boolean {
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

	const needed = (
		slug: SectionSlug,
		complete: boolean,
		done: () => string,
		missing: () => string
	) => ({
		slug,
		required: true,
		status: complete ? ('complete' as const) : ('missing' as const),
		message: complete ? done() : missing()
	});
	const withDefaults = (slug: SectionSlug) => ({
		slug,
		required: false,
		status: 'complete' as const,
		message: m.settings_ready_defaults()
	});
	// The setup order: the first one missing is what every "next" button leads to.
	const sections: ReadinessSection[] = [
		needed(
			'general',
			generalComplete,
			m.settings_ready_general_done,
			m.settings_ready_general_missing
		),
		needed(
			'region',
			regionComplete(config.region),
			m.settings_ready_region_done,
			m.settings_ready_region_missing
		),
		needed(
			'population',
			populationSourceComplete(config.sources.population),
			m.settings_ready_population_done,
			m.settings_ready_population_missing
		),
		needed(
			'osm',
			sourceComplete(config.sources.osm),
			m.settings_ready_osm_done,
			m.settings_ready_osm_missing
		),
		withDefaults('network'),
		{ slug: 'gtfs' as const, required: false, ...gtfsStatus(config) },
		withDefaults('indicators')
	].map((section) => ({
		...section,
		label: SECTION_LABEL[section.slug](),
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
