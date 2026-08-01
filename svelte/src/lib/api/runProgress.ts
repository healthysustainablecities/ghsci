// The single definition of "run progress" shown by every headline view (top-bar
// badge, inline pills, the Indicators big bar, the Explore step count). It's a
// PURE function of the authoritative inputs each view already has — so the badge
// and the bar can never disagree (same function, same query caches), without a
// second progress mechanism.
//
// - indicator_computation / report_generation → "computed indicators": the authoritative
//   read-model count (an indicator is computed per `isComputed`, fed by the live
//   catalog + the run's task statuses). Denominator = catalog size.
// - apply / partial_data_preparation → "build steps done": terminal task count / total.
import { isComputed } from '$lib/components/indicators/logical';
import type { IndicatorListItem } from './indicators';
import type { components } from './schema';

type TaskCounts = components['schemas']['TaskCounts'];

const COMPUTE_KINDS = new Set(['indicator_computation', 'report_generation']);

export type RunProgressCount = { count: number; total: number };

/** Build the slug→task-status overlay from a run's ordered steps (or null when
 *  there's no run in flight). Shared so every caller derives `live` identically. */
export function liveFromSteps(
	steps: ReadonlyArray<{ key: string; status: string }> | undefined | null
): Map<string, string> | null {
	return steps && steps.length ? new Map(steps.map((s) => [s.key, s.status])) : null;
}

/** Canonical headline count for a run. `items`/`live` are only consulted for
 *  compute runs; `taskCounts` only for data-preparation runs — so callers may pass empty
 *  defaults for the dimension that doesn't apply to their run kind.
 *
 *  `running` distinguishes "idle" from "a compute just started but no task status
 *  has arrived yet". Without it, the starting window would fall back to the STALE
 *  catalog (the previous run's computed flags) and the bar would flash e.g. 52/52
 *  then drop to 0/52 once the first all-`pending` statuses land. While running
 *  with no `live` yet, nothing is computed *this run* → 0. */
export function runProgressCount(opts: {
	kind: string | null | undefined;
	items?: readonly IndicatorListItem[];
	live?: Map<string, string> | null;
	taskCounts?: TaskCounts | null;
	running?: boolean;
}): RunProgressCount {
	if (opts.kind && COMPUTE_KINDS.has(opts.kind)) {
		const items = opts.items ?? [];
		const live = opts.live ?? null;
		// Starting window: a compute is in flight but task statuses haven't arrived,
		// so don't count the previous run's stale results — nothing is recomputed yet.
		if (opts.running && !live) {
			return { count: 0, total: items.length };
		}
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
