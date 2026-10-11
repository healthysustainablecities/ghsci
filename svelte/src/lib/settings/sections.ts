// The Settings section registry. The shell renders the sidebar from this list;
// adding a config section = add one entry here + a route under settings/<slug>/.
type SettingsSection = {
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
	{ slug: 'report', label: 'Report' },
	{ slug: 'config', label: 'Config (YAML)' },
	{ slug: 'maintenance', label: 'Maintenance' }
];
