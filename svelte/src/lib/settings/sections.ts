// The Settings section registry. The shell renders the sidebar from this list;
// adding a config section = add one entry here + a route under settings/<slug>/.
export type SettingsSection = {
	slug: string;
	label: string;
};

export const settingsSections: SettingsSection[] = [
	{ slug: 'region', label: 'Region' }
	// next: { slug: 'population', label: 'Population' }, …
];
