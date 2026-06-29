// The Settings section registry. The shell renders the sidebar from this list;
// adding a config section = add one entry here + a route under settings/<slug>/.
export type SettingsSection = {
	slug: string;
	label: string;
};

export const settingsSections: SettingsSection[] = [
	{ slug: 'general', label: 'General' },
	{ slug: 'region', label: 'Region' },
	{ slug: 'population', label: 'Population' },
	{ slug: 'osm', label: 'OSM Data' },
	{ slug: 'network', label: 'Street Network' },
	{ slug: 'open-space', label: 'Open space' },
	{ slug: 'gtfs', label: 'Public transport' },
	{ slug: 'indicators', label: 'Indicators' },
	{ slug: 'config', label: 'Config (YAML)' },
	{ slug: 'maintenance', label: 'Maintenance' }
];

/** The route for a settings section. Every settings page lives at this path, so
 *  this is the single place the URL shape is encoded (used by the sidebar and by
 *  the readiness guidance that deep-links to a section). */
export const settingsHref = (slug: string): string => `/settings/${slug}`;
