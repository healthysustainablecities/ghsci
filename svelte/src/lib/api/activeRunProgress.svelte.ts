// Live progress for whatever run is in flight globally. The top-bar badge AND the
// dashboard status cards follow this ONE binding — same `runProgressCount` inputs — so
// they can never disagree. Call at component init; pass a getter for the project's
// indicator catalog (already a shared, deduped query in both callers). Pages that track
// a bespoke run-id (/explore, /indicators) select their own runId and do NOT use this.
import { activeRun } from '$lib/stores/activeRun.svelte';
import { runProgressQuery } from '$lib/api/layers';
import { runProgressCount, liveFromSteps } from '$lib/api/runProgress';
import type { IndicatorListItem } from '$lib/api/indicators';

export function activeRunProgress(items: () => readonly IndicatorListItem[]) {
	const q = runProgressQuery(() => activeRun.runId);
	const c = $derived(
		runProgressCount({
			kind: activeRun.kind,
			items: items(),
			live: liveFromSteps(q.data?.steps),
			taskCounts: q.data?.task_counts,
			running: activeRun.running
		})
	);
	// Getters (not a snapshot) so reactivity crosses the module boundary.
	return {
		get kind() {
			return activeRun.kind;
		},
		get running() {
			return activeRun.running;
		},
		get count() {
			return c.count;
		},
		get total() {
			return c.total;
		},
		get pct() {
			return c.total ? Math.round((c.count / c.total) * 100) : 0;
		}
	};
}
