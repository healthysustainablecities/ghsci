// WHAT the guided flow is — the single source of truth, an ordered array of
// setup steps. Add / reorder / remove one by editing THIS array; the renderer
// iterates it, so nothing else changes. Copy lives in the inlang messages, held
// as the message functions themselves: looking a message up by its key
// (`m[key]`) makes the bundler keep every message, in every language, on the
// page that does it.

import * as m from '#lib/paraglide/messages.js';
import type { SettingId } from '#lib/settings/registry.js';

type OnboardingStep = {
	/** Where the step leads. */
	id: SettingId;
	/** All that it asks for. */
	covers: readonly SettingId[];
	label: () => string;
	desc: () => string;
};

export const ONBOARDING_STEPS: readonly OnboardingStep[] = [
	{
		id: 'name',
		covers: ['name', 'country', 'target-year'],
		label: m.step_general,
		desc: m.step_general_desc
	},
	{ id: 'boundary', covers: ['boundary'], label: m.step_region, desc: m.step_region_desc },
	{
		id: 'population',
		covers: ['population'],
		label: m.step_population,
		desc: m.step_population_desc
	},
	{ id: 'streets', covers: ['streets'], label: m.step_osm, desc: m.step_osm_desc }
];
