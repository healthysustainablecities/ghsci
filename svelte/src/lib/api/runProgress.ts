// The single definition of "run progress" shown by every headline view (top-bar
// badge, inline pills, the Indicators big bar, the Explore step count). It's a
// PURE function of the authoritative inputs each view already has — so the badge
// and the bar can never disagree (same function, same query caches), without a
// second progress mechanism.
//
// - indicator_only / report_only → "computed indicators": the authoritative
//   read-model count (an indicator is computed per `isComputed`, fed by the live
//   catalog + the run's task statuses). Denominator = catalog size.
// - apply / partial_apply → "build steps done": terminal task count / total.
import { isComputed } from '$lib/components/indicators/logical';
import type { IndicatorListItem } from './indicators';
import type { components } from './schema';

type TaskCounts = components['schemas']['TaskCounts'];

const COMPUTE_KINDS = new Set(['indicator_only', 'report_only']);

export type RunProgressCount = { count: number; total: number };

/** Build the slug→task-status overlay from a run's ordered steps (or null when
 *  there's no run in flight). Shared so every caller derives `live` identically. */
export function liveFromSteps(
	steps: ReadonlyArray<{ key: string; status: string }> | undefined | null
): Map<string, string> | null {
	return steps && steps.length ? new Map(steps.map((s) => [s.key, s.status])) : null;
}

/** Canonical headline count for a run. `items`/`live` are only consulted for
 *  compute runs; `taskCounts` only for apply runs — so callers may pass empty
 *  defaults for the dimension that doesn't apply to their run kind. */
export function runProgressCount(opts: {
	kind: string | null | undefined;
	items?: readonly IndicatorListItem[];
	live?: Map<string, string> | null;
	taskCounts?: TaskCounts | null;
}): RunProgressCount {
	if (opts.kind && COMPUTE_KINDS.has(opts.kind)) {
		const items = opts.items ?? [];
		const live = opts.live ?? null;
		return {
			count: items.filter((it) => isComputed(it, live)).length,
			total: items.length
		};
	}
	const c = opts.taskCounts ?? null;
	return {
		count: c ? c.succeeded + c.failed + c.skipped + c.cancelled : 0,
		total: c?.total ?? 0
	};
}
