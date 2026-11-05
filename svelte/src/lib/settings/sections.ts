// The Settings section registry. The shell renders the sidebar from this list;
// adding a config section = add one entry here + a route under settings/<slug>/.
// Labels are messages, read when shown, once the app's language is known.
import * as m from '#lib/paraglide/messages.js';

/** Each section's name, by slug, in sidebar order. */
export const SECTION_LABEL = {
	general: m.settings_section_general,
	region: m.settings_section_region,
	aggregation: m.settings_section_aggregation,
	population: m.settings_section_population,
	osm: m.settings_section_osm,
	network: m.settings_section_network,
	'open-space': m.settings_section_open_space,
	'green-space': m.settings_section_green_space,
	'urban-heat': m.settings_section_urban_heat,
	gtfs: m.settings_section_gtfs,
	'custom-areas': m.settings_section_custom_areas,
	indicators: m.settings_section_indicators,
	report: m.settings_section_report,
	config: m.settings_section_config,
	maintenance: m.settings_section_maintenance
} satisfies Record<string, () => string>;

type SettingsSection = {
	slug: string;
	readonly label: string;
};

export const settingsSections: SettingsSection[] = Object.entries(SECTION_LABEL).map(
	([slug, label]) => ({
		slug,
		get label() {
			return label();
		}
	})
);
