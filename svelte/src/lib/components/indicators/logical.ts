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

/** Resolve an indicator's display state. While a run is active (`live` maps slug
 *  → task status), the live task OWNS the status — so a previously-computed
 *  indicator being recomputed shows pending/running until *this* run finishes it,
 *  rather than staying green off the stale listing (which 409s mid-run and can't
 *  be refetched). `skipped`/`cancelled` (e.g. a reused-result task) and slugs not
 *  in the run fall back to the persisted `computed` flag. */
export function indicatorState(
	item: IndicatorListItem,
	live: Map<string, string> | null,
	running: boolean
): IndicatorState {
	switch (live?.get(item.slug)) {
		case 'succeeded':
			return 'computed';
		case 'failed':
			return 'failed';
		case 'running':
			return 'running';
		case 'pending':
		case 'ready':
			return 'pending';
	}
	// No overriding live task (absent / skipped / cancelled): the persisted result.
	if (item.computed) return 'computed';
	return running ? 'pending' : 'idle';
}

/** Whether a result currently exists — drives counts/progress. Mirrors
 *  {@link indicatorState}'s `computed` verdict. */
export function isComputed(item: IndicatorListItem, live: Map<string, string> | null): boolean {
	return indicatorState(item, live, false) === 'computed';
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

/** Roll a metric's per-grain states up to one parent state. A metric reads as the
 *  "worst" of its grains so problems surface: failed if any grain failed, else
 *  running/pending if any is in flight, else computed only when ALL grains are,
 *  else idle. Mirrors the precedence the per-slug {@link indicatorState} uses. */
export function aggregateState(
	members: IndicatorListItem[],
	live: Map<string, string> | null,
	running: boolean
): IndicatorState {
	const states = members.map((m) => indicatorState(m, live, running));
	if (states.includes('failed')) return 'failed';
	if (states.includes('running')) return 'running';
	if (states.includes('pending')) return 'pending';
	if (states.length > 0 && states.every((s) => s === 'computed')) return 'computed';
	return 'idle';
}

/** Count a metric's grains that currently have a result (drives the `n/total`). */
export function computedCount(
	members: IndicatorListItem[],
	live: Map<string, string> | null
): number {
	return members.filter((m) => isComputed(m, live)).length;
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
