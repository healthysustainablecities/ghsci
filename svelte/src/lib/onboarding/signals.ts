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
import {
	resultsViewable,
	type AnalysisState,
	type AnalysisComponentState
} from '$lib/api/analysis';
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

/** Map layers are "built" once their state is `current` or `stale`. The backend
 *  reports `missing` for never-built and `running` mid-build, so neither status
 *  false-positives as done; `stale` only ever means "built before, inputs since
 *  changed". `unknown` while the query is still loading (R4). */
function builtAsDone(state: AnalysisComponentState | undefined, loading: boolean): StepState {
	if (state === undefined) return loading ? 'unknown' : 'todo';
	return state.status === 'current' || state.status === 'stale' ? 'done' : 'todo';
}

/** Indicators are "done" once ANY indicator has a stored result — read from the
 *  actual catalog, NOT the analysis freshness status. The freshness `status` is
 *  unreliable here: during a map build the backend reports indicators as `stale`
 *  (with no reason codes) even though none have ever been computed. The catalog's
 *  `computed` flag is the authoritative "have results?" signal. */
function computedAsDone(
	items: readonly IndicatorListItem[] | undefined,
	loading: boolean
): StepState {
	if (items === undefined) return loading ? 'unknown' : 'todo';
	return items.some((i) => i.computed) ? 'done' : 'todo';
}

export function computeSignals(input: ComputeInput): OnboardingSignals {
	const { config, analysis, indicators, loading } = input;
	const resultsDone = analysis === undefined && loading;
	return {
		readiness: getProjectReadiness(config),
		ingest: builtAsDone(analysis?.map_layers, loading),
		indicators: computedAsDone(indicators, loading),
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
