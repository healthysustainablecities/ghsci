// The Settings section registry. The shell renders the sidebar from this list;
// adding a config section = add one entry here + a route under settings/<slug>/.
export type SettingsSection = {
	slug: string;
	label: string;
};

export const settingsSections: SettingsSection[] = [
	{ slug: 'general', label: 'General' },
	{ slug: 'region', label: 'Region' },
	{ slug: 'aggregation', label: 'Aggregation' },
	{ slug: 'population', label: 'Population' },
	{ slug: 'osm', label: 'OSM Data' },
	{ slug: 'network', label: 'Street Network' },
	{ slug: 'open-space', label: 'Open space' },
	{ slug: 'gtfs', label: 'Public transport' },
	{ slug: 'indicators', label: 'Indicators' },
	{ slug: 'config', label: 'Config (YAML)' },
	{ slug: 'maintenance', label: 'Maintenance' }
];

// The URL shape now lives in `lib/nav/paths.ts` (routes are project-scoped, so a
// section path needs the project id). Re-exported here so existing importers of
// `settingsHref` keep one import site.
export { settingsHref } from '#lib/nav/paths.js';
