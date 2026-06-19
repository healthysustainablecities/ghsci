import type { ProjectDraftConfig } from '$lib/stores/project.svelte';

export type ReadinessStatus = 'complete' | 'missing' | 'warning' | 'optional';

export type ReadinessSection = {
	slug: string;
	label: string;
	href: string;
	status: ReadinessStatus;
	severity: 'none' | 'warning';
	marker: '*' | '•' | '';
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

const SECTION_GUIDES: Record<string, SettingsGuide> = {
	name: {
		slug: 'general',
		label: 'General',
		href: '/settings/general',
		hint: 'Set project name, country, and target year.'
	},
	country: {
		slug: 'general',
		label: 'General',
		href: '/settings/general',
		hint: 'Set the project country code.'
	},
	target_year: {
		slug: 'general',
		label: 'General',
		href: '/settings/general',
		hint: 'Set the analysis target year.'
	},
	region: {
		slug: 'region',
		label: 'Region',
		href: '/settings/region',
		hint: 'Define and update the study area.'
	},
	sources: {
		slug: 'population',
		label: 'Sources',
		href: '/settings/population',
		hint: 'Configure population and OSM sources.'
	},
	street_network: {
		slug: 'network',
		label: 'Street Network',
		href: '/settings/network',
		hint: 'Review street-network settings.'
	},
	indicators: {
		slug: 'indicators',
		label: 'Indicators',
		href: '/settings/indicators',
		hint: 'Review indicator overrides.'
	}
};

export function settingsGuideForConfigPath(path: string): SettingsGuide {
	const parts = path.replace(/^\//, '').split('/');
	const first = parts[0] || 'name';
	if (first === 'sources' && parts[1] === 'osm') {
		return {
			slug: 'osm',
			label: 'OSM Data',
			href: '/settings/osm',
			hint: 'Configure the OSM source.'
		};
	}
	if (first === 'sources' && parts[1] === 'gtfs') {
		return {
			slug: 'gtfs',
			label: 'Public transport',
			href: '/settings/gtfs',
			hint: 'Review GTFS feeds.'
		};
	}
	return (
		SECTION_GUIDES[first] ?? {
			slug: 'general',
			label: first,
			href: '/settings/general',
			hint: 'Needs attention.'
		}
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

function regionComplete(region: ProjectDraftConfig['region']): boolean {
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

function gtfsStatus(config: ProjectDraftConfig): Pick<ReadinessSection, 'status' | 'message'> {
	const feeds = config.sources.gtfs ?? [];
	if (feeds.length === 0) {
		return { status: 'optional', message: 'Optional. Add public transport feeds when needed.' };
	}
	const invalid = feeds.some((feed) => {
		const params = feed.params ?? {};
		const hasSource = hasText(params.source_path) || !!params.fetch?.feed_id;
		return !hasSource || !hasText(params.representative_date) || !hasText(params.time_window);
	});
	if (invalid) return { status: 'warning', message: 'Some GTFS feeds need attention.' };
	return { status: 'complete', message: 'Configured.' };
}

function guidanceFor(
	slug: string,
	status: ReadinessStatus
): Pick<ReadinessSection, 'guidanceTitle' | 'guidanceMessage' | 'severity' | 'marker'> {
	if (status === 'complete' || status === 'optional') {
		return { guidanceTitle: '', guidanceMessage: '', severity: 'none', marker: '' };
	}
	const required = status === 'missing';
	const marker = required ? '*' : '•';
	const base = { severity: 'warning' as const, marker: marker as '*' | '•' };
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
			guidanceMessage: 'Define and update the study area before building the map.'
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
	const populationComplete = sourceComplete(config.sources.population);
	const osmComplete = sourceComplete(config.sources.osm);
	const gtfs = gtfsStatus(config);

	const baseSections: Array<
		Omit<ReadinessSection, 'guidanceTitle' | 'guidanceMessage' | 'severity' | 'marker'>
	> = [
		{
			slug: 'general',
			label: 'General',
			href: '/settings/general',
			status: generalComplete ? 'complete' : 'missing',
			required: true,
			message: generalComplete ? 'Project basics are set.' : 'Add project name, country, and year.'
		},
		{
			slug: 'region',
			label: 'Region',
			href: '/settings/region',
			status: regionComplete(config.region) ? 'complete' : 'missing',
			required: true,
			message: regionComplete(config.region)
				? 'Study area is ready.'
				: 'Define and update the study area.'
		},
		{
			slug: 'population',
			label: 'Population',
			href: '/settings/population',
			status: populationComplete ? 'complete' : 'missing',
			required: true,
			message: populationComplete ? 'Population source is ready.' : 'Choose a population source.'
		},
		{
			slug: 'osm',
			label: 'OSM Data',
			href: '/settings/osm',
			status: osmComplete ? 'complete' : 'missing',
			required: true,
			message: osmComplete ? 'OSM source is ready.' : 'Choose an OSM source.'
		},
		{
			slug: 'network',
			label: 'Street Network',
			href: '/settings/network',
			status: 'complete',
			required: false,
			message: 'Defaults are ready.'
		},
		{
			slug: 'gtfs',
			label: 'Public transport',
			href: '/settings/gtfs',
			status: gtfs.status,
			required: false,
			message: gtfs.message
		},
		{
			slug: 'indicators',
			label: 'Indicators',
			href: '/settings/indicators',
			status: 'complete',
			required: false,
			message: 'Defaults are ready.'
		}
	];
	const sections: ReadinessSection[] = baseSections.map((section) => ({
		...section,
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
		firstMissingHref: missingRequired[0]?.href ?? '/explore'
	};
}
