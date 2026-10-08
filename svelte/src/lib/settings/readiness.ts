import { representativeDateIsAnalysed, timeWindowIsValid } from '#lib/api/gtfs.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';
import { relativeSettingsPath } from '#lib/nav/paths.js';

export type ReadinessStatus = 'complete' | 'missing' | 'warning' | 'optional';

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
// segment (a different key space from the section slug), and the labels here are
// the guidance-context labels (e.g. 'Sources' for the population/OSM group),
// which intentionally differ from the sidebar labels in `settings/sections.ts`
// — so this stays its own table. Only the route is shared, via `settingsHref`.
const SECTION_GUIDES: Record<string, Omit<SettingsGuide, 'href'>> = {
	name: { slug: 'general', label: 'General', hint: 'Set project name, country, and target year.' },
	country: { slug: 'general', label: 'General', hint: 'Set the project country code.' },
	target_year: { slug: 'general', label: 'General', hint: 'Set the analysis target year.' },
	region: { slug: 'region', label: 'Region', hint: 'Define the study area.' },
	metric_crs: { slug: 'region', label: 'Region', hint: 'Set the map projection.' },
	// No setting of its own: the grid carries the method.
	methodology: { slug: 'aggregation', label: 'Aggregation', hint: 'Choose the grid.' },
	aggregation: {
		slug: 'aggregation',
		label: 'Aggregation',
		hint: 'Choose the analysis grid results are aggregated on.'
	},
	sources: {
		slug: 'population',
		label: 'Sources',
		hint: 'Configure population and OSM sources.'
	},
	street_network: {
		slug: 'network',
		label: 'Street Network',
		hint: 'Review street-network settings.'
	},
	indicators: { slug: 'indicators', label: 'Indicators', hint: 'Review indicator overrides.' }
};

function guideWithHref(g: Omit<SettingsGuide, 'href'>): SettingsGuide {
	return { ...g, href: relativeSettingsPath(g.slug) };
}

export function settingsGuideForConfigPath(path: string): SettingsGuide {
	const parts = path.replace(/^\//, '').split('/');
	const first = parts[0] || 'name';
	if (first === 'sources' && parts[1] === 'osm') {
		return guideWithHref({ slug: 'osm', label: 'OSM Data', hint: 'Configure the OSM source.' });
	}
	if (first === 'sources' && parts[1] === 'gtfs') {
		return guideWithHref({ slug: 'gtfs', label: 'Public transport', hint: 'Review GTFS feeds.' });
	}
	return guideWithHref(
		SECTION_GUIDES[first] ?? { slug: 'general', label: first, hint: 'Needs attention.' }
	);
}

export type ProjectReadiness = {
	sections: ReadinessSection[];
	required: ReadinessSection[];
	missingRequired: ReadinessSection[];
	warnings: ReadinessSection[];
	completedRequiredCount: number;
	requiredCount: number;
	complete: boolean;
	firstMissingHref: string;
};

function hasText(value: unknown): value is string {
	return typeof value === 'string' && value.trim().length > 0;
}

function validYear(value: unknown): value is number {
	return typeof value === 'number' && Number.isInteger(value) && value >= 1900 && value <= 2100;
}

function validCountry(value: unknown): boolean {
	return typeof value === 'string' && /^[A-Z]{2}$/.test(value);
}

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
		case 'geojson':
			return region.geojson != null;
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
		return { status: 'optional', message: 'Optional. Add public transport feeds when needed.' };
	}
	const invalid = feeds.some((feed) => {
		const params = feed.params ?? {};
		const hasSource = hasText(params.source_path) || !!params.fetch?.feed_id;
		// Mirror the backend's GTFS rules, not just one of them. A window is a problem only
		// when PRESENT AND MALFORMED (omitting it is valid — the backend defaults it), and
		// `representative_date` must fall on a day the analysis actually covers, or Apply
		// 422s while this sidebar still reads "Configured."
		//
		// No separate `hasText(representative_date)` check: `representativeDateIsAnalysed`
		// already subsumes it (it returns false for a non-string, and `/^\d{8}$/` cannot
		// match a blank), and is strictly stronger — it also rejects "2023", which `hasText`
		// happily passes.
		return (
			!hasSource ||
			!timeWindowIsValid(params.time_window) ||
			!representativeDateIsAnalysed(
				params.representative_date,
				params.time_window,
				params.service_days
			)
		);
	});
	if (invalid) return { status: 'warning', message: 'Some GTFS feeds need attention.' };
	return { status: 'complete', message: 'Configured.' };
}

function guidanceFor(
	slug: string,
	status: ReadinessStatus
): Pick<ReadinessSection, 'guidanceTitle' | 'guidanceMessage' | 'severity'> {
	if (status === 'complete' || status === 'optional') {
		return { guidanceTitle: '', guidanceMessage: '', severity: 'none' };
	}
	const base = { severity: 'warning' as const };
	if (slug === 'general') {
		return {
			...base,
			guidanceTitle: 'Project details required',
			guidanceMessage:
				'Set the project name, country code, and target year before building the map.'
		};
	}
	if (slug === 'region') {
		return {
			...base,
			guidanceTitle: 'Study area required',
			guidanceMessage: 'Define the study area before building the map.'
		};
	}
	if (slug === 'population') {
		return {
			...base,
			guidanceTitle: 'Population source required',
			guidanceMessage:
				'Choose a population source so density and access indicators can be computed.'
		};
	}
	if (slug === 'osm') {
		return {
			...base,
			guidanceTitle: 'OSM source required',
			guidanceMessage: 'Choose an OpenStreetMap source for networks, places, and open-space layers.'
		};
	}
	if (slug === 'gtfs') {
		return {
			...base,
			guidanceTitle: 'Public transport needs attention',
			guidanceMessage: 'Review configured GTFS feeds or remove incomplete entries.'
		};
	}
	return {
		...base,
		guidanceTitle: 'Settings need attention',
		guidanceMessage: 'Review this section before continuing.'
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
			label: 'General',
			status: generalComplete ? 'complete' : 'missing',
			required: true,
			message: generalComplete ? 'Project basics are set.' : 'Add project name, country, and year.'
		},
		{
			slug: 'region',
			label: 'Region',
			status: regionComplete(config.region) ? 'complete' : 'missing',
			required: true,
			message: regionComplete(config.region) ? 'Study area is ready.' : 'Define the study area.'
		},
		{
			slug: 'population',
			label: 'Population',
			status: populationComplete ? 'complete' : 'missing',
			required: true,
			message: populationComplete
				? 'Population source is ready.'
				: 'Choose a population source, or upload a raster.'
		},
		{
			slug: 'osm',
			label: 'OSM Data',
			status: osmComplete ? 'complete' : 'missing',
			required: true,
			message: osmComplete ? 'OSM source is ready.' : 'Choose an OSM source.'
		},
		{
			slug: 'network',
			label: 'Street Network',
			status: 'complete',
			required: false,
			message: 'Defaults are ready.'
		},
		{
			slug: 'gtfs',
			label: 'Public transport',
			status: gtfs.status,
			required: false,
			message: gtfs.message
		},
		{
			slug: 'indicators',
			label: 'Indicators',
			status: 'complete',
			required: false,
			message: 'Defaults are ready.'
		}
	];
	const sections: ReadinessSection[] = baseSections.map((section) => ({
		...section,
		href: relativeSettingsPath(section.slug),
		...guidanceFor(section.slug, section.status)
	}));

	const required = sections.filter((section) => section.required);
	const missingRequired = required.filter((section) => section.status === 'missing');
	const warnings = sections.filter((section) => section.status === 'warning');
	const completedRequiredCount = required.length - missingRequired.length;

	return {
		sections,
		required,
		missingRequired,
		warnings,
		completedRequiredCount,
		requiredCount: required.length,
		complete: missingRequired.length === 0,
		// Relative, like every other href here — the consumer scopes it to the open
		// project. Falls back to the workspace when nothing is missing.
		firstMissingHref: missingRequired[0]?.href ?? 'analysis'
	};
}
