// The words every run surface shows from one RunProgress. Kept apart from lib/workflow/progress.ts so the model stays
// numbers and this stays copy.
import * as m from '#lib/paraglide/messages.js';
import type { RunProgress } from '#lib/workflow/progress.js';
import { phaseActivity } from '#lib/workflow/vocabulary.js';

/** What a surface knows about each phase beyond the model. */
export type RunPhaseInfo = {
	key: string;
	startedAt?: string | null;
	stepsTotal?: number;
	stepsDone?: number;
};

export type RunView = {
	/** "Computing indicators" — the one part announced to screen readers. */
	headline: string;
	/** "11 of 58 done", or "Publishing results" once every step is. */
	stepShort: string | null;
	/** Whole percent, or null while the run has no phases to count. */
	percent: number | null;
};

export function runView(
	progress: RunProgress,
	phases: ReadonlyArray<RunPhaseInfo>,
	{ cancelling = false }: { cancelling?: boolean } = {}
): RunView {
	const info = new Map(phases.map((phase) => [phase.key, phase]));
	const running = progress.segments.find((segment) => segment.state === 'running');
	const next = progress.segments.find((segment) => segment.state === 'queued');
	const started = progress.segments.some((segment) => !!info.get(segment.key)?.startedAt);

	let headline: string;
	let stepShort: string | null = null;
	if (cancelling) headline = m.run_cancelling();
	else if (running) {
		headline = phaseActivity(running.key);
		const phase = info.get(running.key);
		if (phase?.stepsTotal) {
			const done = phase.stepsDone ?? 0;
			const total = phase.stepsTotal;
			stepShort = done < total ? m.run_step({ done, total }) : m.run_publishing();
		}
	} else if (next && started) headline = phaseActivity(next.key);
	else headline = m.run_waiting();

	const { fraction } = progress;
	return {
		headline,
		stepShort,
		percent: fraction === null ? null : Math.round(fraction * 100)
	};
}
