// The words every run surface shows from one RunProgress. Kept apart from
// lib/workflow/progress.ts so the model stays numbers and this stays copy.
import * as m from '#lib/paraglide/messages.js';
import type { CountedPhase, RunProgress } from '#lib/workflow/progress.js';
import { phaseActivity } from '#lib/workflow/vocabulary.js';

type RunView = {
	/** "Computing indicators" — the one part announced to screen readers. */
	headline: string;
	/** "11 of 58 done", or "Publishing results" once every step is. */
	stepShort: string | null;
	/** The running phase's steps, while some are still to do. */
	count: { done: number; total: number } | null;
	/** Whole percent, or null while the run has no phases to count. */
	percent: number | null;
};

export function runView(
	progress: RunProgress,
	phases: readonly CountedPhase[],
	{ cancelling = false }: { cancelling?: boolean } = {}
): RunView {
	const info = new Map(phases.map((phase) => [phase.key, phase]));
	const running = progress.segments.find((segment) => segment.state === 'running');
	const next = progress.segments.find((segment) => segment.state === 'queued');
	const started = progress.segments.some((segment) => !!info.get(segment.key)?.startedAt);

	let headline: string;
	let stepShort: string | null = null;
	let count: RunView['count'] = null;
	if (cancelling) headline = m.run_cancelling();
	else if (running) {
		headline = phaseActivity(running.key);
		const { stepsTotal: total, stepsDone: done = 0 } = info.get(running.key) ?? {};
		if (total) {
			count = done < total ? { done, total } : null;
			stepShort = count ? m.run_step(count) : m.run_publishing();
		}
	} else if (next && started) headline = phaseActivity(next.key);
	else headline = m.run_waiting();

	const { fraction } = progress;
	return {
		headline,
		stepShort,
		count,
		percent: fraction === null ? null : Math.round(fraction * 100)
	};
}
