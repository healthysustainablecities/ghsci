// WHAT the guided flow is — the single source of truth, an ordered array of
// setup steps. Add / reorder / remove one by editing THIS array; the renderer
// iterates it, so nothing else changes. Copy lives in the inlang messages, held
// as the message functions themselves: looking a message up by its key
// (`m[key]`) makes the bundler keep every message, in every language, on the
// page that does it.
//
// A step `id` IS the readiness section slug. That single linkage is the whole
// "how a step is done" story — it used to live in a signals.ts that also
// derived run/results milestones from the workflow queries, but the dashboard
// reports those itself, from freshness, and never read these.

import * as m from '#lib/paraglide/messages.js';
import type { ProjectReadiness } from '#lib/settings/readiness.js';

type OnboardingStep = {
	/** Stable, route-decoupled — and the readiness section slug. */
	id: string;
	label: () => string;
	desc: () => string;
};

export const ONBOARDING_STEPS: readonly OnboardingStep[] = [
	{ id: 'general', label: m.step_general, desc: m.step_general_desc },
	{ id: 'region', label: m.step_region, desc: m.step_region_desc },
	{ id: 'population', label: m.step_population, desc: m.step_population_desc },
	{ id: 'osm', label: m.step_osm, desc: m.step_osm_desc }
];

function section(readiness: ProjectReadiness, id: string) {
	return readiness.sections.find((s) => s.slug === id);
}

/** Done per the section's own readiness (pure; sync). */
export function stepDone(readiness: ProjectReadiness, id: string): boolean {
	return section(readiness, id)?.status === 'complete';
}

/** Route for a step, RELATIVE to the project root (reuse readiness' own href). */
export function stepHref(readiness: ProjectReadiness, id: string): string {
	return section(readiness, id)?.href ?? '/';
}
