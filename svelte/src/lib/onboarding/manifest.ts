// WHAT the guided flow is — the single source of truth, an ordered array of
// steps. Add / reorder / remove a stage by editing THIS array; the renderer and
// the welcome overview both iterate it, so nothing else changes. Copy lives in
// the inlang messages (typed `keyof typeof m`, so a renamed key is a build
// error); HOW a step is "done" lives in signals.ts. A step `id` is stable and
// route-decoupled — moving a section's URL doesn't break the linkage.

import type { Component } from 'svelte';
// Stage icons mirror the real top-bar nav (nav/sections.ts): Configure→Settings,
// Explore→Map, Compute→Calculator (Indicators), Results→BarChart3 — so the
// welcome teaches the icons the user will actually navigate by.
import { BarChart3, Calculator, Map, Settings } from '@lucide/svelte';
import * as m from '$lib/paraglide/messages';
import { setupState, setupHref, type OnboardingSignals, type StepState } from './signals';

export type OnboardingStep = {
	id: string;
	group: 'setup' | 'workflow';
	labelKey: keyof typeof m;
	descKey: keyof typeof m;
	/** Action-phrased label for the "next step" CTA (welcome button). */
	ctaKey: keyof typeof m;
	state: (s: OnboardingSignals) => StepState;
	href: (s: OnboardingSignals) => string;
};

export const ONBOARDING_STEPS: readonly OnboardingStep[] = [
	{
		id: 'general',
		group: 'setup',
		labelKey: 'step_general',
		descKey: 'step_general_desc',
		ctaKey: 'step_general_cta',
		state: (s) => setupState(s, 'general'),
		href: (s) => setupHref(s, 'general')
	},
	{
		id: 'region',
		group: 'setup',
		labelKey: 'step_region',
		descKey: 'step_region_desc',
		ctaKey: 'step_region_cta',
		state: (s) => setupState(s, 'region'),
		href: (s) => setupHref(s, 'region')
	},
	{
		id: 'population',
		group: 'setup',
		labelKey: 'step_population',
		descKey: 'step_population_desc',
		ctaKey: 'step_population_cta',
		state: (s) => setupState(s, 'population'),
		href: (s) => setupHref(s, 'population')
	},
	{
		id: 'osm',
		group: 'setup',
		labelKey: 'step_osm',
		descKey: 'step_osm_desc',
		ctaKey: 'step_osm_cta',
		state: (s) => setupState(s, 'osm'),
		href: (s) => setupHref(s, 'osm')
	},
	{
		id: 'ingest',
		group: 'workflow',
		labelKey: 'step_ingest',
		descKey: 'step_ingest_desc',
		ctaKey: 'step_ingest_cta',
		state: (s) => s.ingest,
		href: () => '/explore'
	},
	{
		id: 'indicators',
		group: 'workflow',
		labelKey: 'step_indicators',
		descKey: 'step_indicators_desc',
		ctaKey: 'step_indicators_cta',
		state: (s) => s.indicators,
		href: () => '/indicators'
	},
	{
		id: 'results',
		group: 'workflow',
		labelKey: 'step_results',
		descKey: 'step_results_desc',
		ctaKey: 'step_results_cta',
		state: (s) => s.results,
		href: () => '/results'
	}
];

/** The single next action — first step not yet done. Drives the welcome CTA and
 *  the checklist "next" highlight off one definition. Null when all done. */
export function nextStep(signals: OnboardingSignals): OnboardingStep | null {
	return ONBOARDING_STEPS.find((s) => s.state(signals) !== 'done') ?? null;
}

/** The four headline stages shown in the welcome dialog — a fixed route through
 *  the product (Configure → Explore → Compute → Results). Copy stays in the
 *  inlang messages; the icon mirrors the real nav. Monochrome by design. */
type OnboardingStage = {
	nameKey: keyof typeof m;
	descKey: keyof typeof m;
	icon: Component;
};

export const ONBOARDING_STAGES: readonly OnboardingStage[] = [
	{
		nameKey: 'welcome_stage_configure_name',
		descKey: 'welcome_stage_configure_desc',
		icon: Settings
	},
	{ nameKey: 'welcome_stage_explore_name', descKey: 'welcome_stage_explore_desc', icon: Map },
	{
		nameKey: 'welcome_stage_compute_name',
		descKey: 'welcome_stage_compute_desc',
		icon: Calculator
	},
	{ nameKey: 'welcome_stage_results_name', descKey: 'welcome_stage_results_desc', icon: BarChart3 }
];
