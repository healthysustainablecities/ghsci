// Display model for the /indicators page. The catalog is a single unified set —
// one slug per metric, with the legacy/modern method choice expressed as a
// *parameter*. So a "row" is just a catalog item; this module only groups items
// into ordered family cards and resolves per-item display state.
import type { Component } from 'svelte';
import type { IndicatorListItem } from '$lib/api/indicators';
import type { MetricFamily } from '$lib/api/metrics';
import { familyKey, familyLabel, familyIcon, familyRank } from './families';

export type FamilyGroup = {
	key: string;
	label: string;
	icon: Component;
	rows: IndicatorListItem[];
};

/** One conceptual metric across its spatial grains — the catalog `MetricFamily`
 *  joined to this project's per-slug status. `members` are the real catalog rows
 *  (one per grain, finest → coarsest), each carrying its own computed/status. */
export type MetricRow = {
	key: string;
	name: string;
	category: string | null;
	/** Natural-language description for the metric, taken from its finest-grain
	 *  member (the family name derives from the same member). Null when the
	 *  catalog carries none. */
	description: string | null;
	members: IndicatorListItem[];
};

/** A category card holding one expandable row per metric. */
export type MetricCardGroup = {
	key: string;
	label: string;
	icon: Component;
	metrics: MetricRow[];
};

export type IndicatorState = 'computed' | 'running' | 'pending' | 'failed' | 'idle';

/** Resolve an indicator's display state from the persisted listing.
 *
 *  This used to take a `live` map (slug → task status) fed by an SSE stream, which
 *  let a task status override the listing mid-run. That stream is gone: the
 *  catalog is polled and a row's `computed` flag is read from one settled
 *  generation, so there is no second source to reconcile against. */
export function indicatorState(item: IndicatorListItem, running: boolean): IndicatorState {
	if (item.computed) return 'computed';
	return running ? 'pending' : 'idle';
}

/** Bucket catalog items into ordered family groups. */
export function groupByFamily(items: IndicatorListItem[]): FamilyGroup[] {
	const groups = new Map<string, IndicatorListItem[]>();
	for (const it of items) {
		const fk = familyKey(it.category);
		const arr = groups.get(fk);
		if (arr) arr.push(it);
		else groups.set(fk, [it]);
	}
	return [...groups.entries()]
		.map(([key, rows]) => {
			// Run order: producers before the composites/rollups that consume them
			// (backend `execution_order`), tie-broken by name.
			rows.sort((a, b) => a.execution_order - b.execution_order || a.name.localeCompare(b.name));
			return { key, label: familyLabel(key), icon: familyIcon(key), rows };
		})
		.sort((a, b) => familyRank(a.key) - familyRank(b.key) || a.label.localeCompare(b.label));
}

/** Join the catalog metric families to this project's per-slug listing and bucket
 *  them into ordered category cards — one expandable row per metric (its grains as
 *  children) instead of one flat row per slug. Families inherit their finest
 *  member's category (the backend projection), so grid/city rollups rejoin their
 *  base metric rather than scattering into a separate "aggregation" card. */
export function groupByMetricFamily(
	families: MetricFamily[],
	items: IndicatorListItem[]
): MetricCardGroup[] {
	const itemBySlug = new Map(items.map((it) => [it.slug, it]));
	const groups = new Map<string, MetricRow[]>();

	for (const fam of families) {
		// Resolve grains (finest → coarsest) to real catalog rows; skip any the
		// listing doesn't carry (defensive — the listing is the full catalog).
		const members = fam.grains
			.map((g) => itemBySlug.get(g.slug))
			.filter((it): it is IndicatorListItem => it != null);
		if (members.length === 0) continue;
		const fk = familyKey(fam.category);
		const row: MetricRow = {
			key: fam.key,
			name: fam.name,
			category: fam.category,
			description: members[0]?.description ?? null,
			members
		};
		const arr = groups.get(fk);
		if (arr) arr.push(row);
		else groups.set(fk, [row]);
	}

	return [...groups.entries()]
		.map(([key, metrics]) => {
			// Run order: a metric's position is when its earliest grain runs (min
			// member `execution_order`), so producers sort before their rollups.
			metrics.sort(
				(a, b) => execOrder(a.members) - execOrder(b.members) || a.name.localeCompare(b.name)
			);
			return { key, label: familyLabel(key), icon: familyIcon(key), metrics };
		})
		.sort((a, b) => familyRank(a.key) - familyRank(b.key) || a.label.localeCompare(b.label));
}

/** A metric family's run position — the earliest execution order among its grains. */
function execOrder(members: IndicatorListItem[]): number {
	return Math.min(...members.map((m) => m.execution_order));
}
