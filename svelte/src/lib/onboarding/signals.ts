// HOW a step is "done" — the single place that knows where onboarding state
// comes from. PURE: `computeSignals` takes already-resolved values and returns a
// flat typed snapshot. It does NOT call the TanStack queries itself — those are
// reactive, so reading them here (once) would capture a stale snapshot. The
// component wires reactivity via `$derived.by(() => computeSignals(...))`,
// exactly as AppTopBar already composes `resultsViewable(...)` inside `$derived`.
//
// A backend/state-shape change edits THIS file (+ the one `$derived` that feeds
// it); the manifest and the renderer never change.

import { getProjectReadiness, type ProjectReadiness } from '$lib/settings/readiness';
import { resultsViewable, type AnalysisState } from '$lib/api/analysis';
import type { IndicatorListItem } from '$lib/api/indicators';
import type { ProjectDraftConfig } from '$lib/stores/project/types';

/** Tri-state so the checklist can show "unknown" while async workflow queries
 *  load, instead of flashing a step as not-done (R4). */
export type StepState = 'done' | 'todo' | 'unknown';

export type OnboardingSignals = {
	/** Setup sections — pure over the draft config, never unknown. */
	readiness: ProjectReadiness;
	/** Map layers ingested (apply run succeeded). */
	ingest: StepState;
	/** Indicators computed. */
	indicators: StepState;
	/** Results viewable right now. */
	results: StepState;
};

type ComputeInput = {
	config: ProjectDraftConfig;
	analysis: AnalysisState | null | undefined;
	indicators: readonly IndicatorListItem[] | undefined;
	/** True while the workflow queries have no data yet → workflow steps render
	 *  'unknown' rather than 'todo'. */
	loading: boolean;
};

/** A component-state "exists" (current or stale) counts as done for a milestone:
 *  the user has reached it. Only missing/failed/running mean not-yet-done. */
function existsAsDone(status: string | undefined, loading: boolean): StepState {
	if (status === undefined) return loading ? 'unknown' : 'todo';
	return status === 'current' || status === 'stale' ? 'done' : 'todo';
}

export function computeSignals(input: ComputeInput): OnboardingSignals {
	const { config, analysis, indicators, loading } = input;
	const resultsDone = analysis === undefined && loading;
	return {
		readiness: getProjectReadiness(config),
		ingest: existsAsDone(analysis?.map_layers.status, loading),
		indicators: existsAsDone(analysis?.indicators.status, loading),
		results: resultsDone ? 'unknown' : resultsViewable(indicators ?? [], analysis) ? 'done' : 'todo'
	};
}

/** Status of a setup section by readiness slug (pure; sync). */
export function setupState(signals: OnboardingSignals, slug: string): StepState {
	const section = signals.readiness.sections.find((s) => s.slug === slug);
	return section?.status === 'complete' ? 'done' : 'todo';
}

/** Route for a setup section by readiness slug (reuse readiness' own href). */
export function setupHref(signals: OnboardingSignals, slug: string): string {
	return signals.readiness.sections.find((s) => s.slug === slug)?.href ?? '/';
}
