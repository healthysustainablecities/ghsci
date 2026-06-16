// Merge model for the /indicators page. A `__legacy` slug is NOT a distinct
// indicator — it's the same conceptual indicator computed with the legacy-v0
// formula, paired to its modern twin via `variant_slug`. We collapse each
// modern↔legacy pair into ONE logical row so the catalog isn't doubled; the
// legacy variant surfaces only via the parity-compare toggle.
import type { Component } from 'svelte';
import type { IndicatorListItem } from '$lib/api/indicators';
import { familyKey, familyLabel, familyIcon, familyRank } from './families';

export type LogicalIndicator = {
	/** Conceptual key = the modern slug (or an orphan legacy's own slug). */
	key: string;
	/** The row we display: the modern formula, or the only item when unpaired. */
	primary: IndicatorListItem;
	/** The legacy-v0 twin, when one exists. */
	legacy?: IndicatorListItem;
};

export type FamilyGroup = {
	key: string;
	label: string;
	icon: Component;
	rows: LogicalIndicator[];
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

/** Collapse modern↔legacy pairs into logical indicators. An orphan `__legacy`
 *  item whose modern twin is absent becomes its own primary (never dropped). */
export function buildLogicalIndicators(items: IndicatorListItem[]): LogicalIndicator[] {
	const buckets = new Map<string, IndicatorListItem[]>();
	for (const it of items) {
		const key = it.is_legacy ? (it.variant_slug ?? it.slug) : it.slug;
		const arr = buckets.get(key);
		if (arr) arr.push(it);
		else buckets.set(key, [it]);
	}
	const out: LogicalIndicator[] = [];
	for (const [key, group] of buckets) {
		const primary = group.find((g) => !g.is_legacy) ?? group[0];
		const legacy = group.find((g) => g.is_legacy && g !== primary);
		out.push({ key, primary, legacy });
	}
	return out;
}

/** Bucket logical indicators into ordered family groups with computed counts. */
export function groupByFamily(logical: LogicalIndicator[]): FamilyGroup[] {
	const groups = new Map<string, LogicalIndicator[]>();
	for (const li of logical) {
		const fk = familyKey(li.primary.category);
		const arr = groups.get(fk);
		if (arr) arr.push(li);
		else groups.set(fk, [li]);
	}
	return [...groups.entries()]
		.map(([key, rows]) => {
			rows.sort((a, b) => a.primary.name.localeCompare(b.primary.name));
			return { key, label: familyLabel(key), icon: familyIcon(key), rows };
		})
		.sort((a, b) => familyRank(a.key) - familyRank(b.key) || a.label.localeCompare(b.label));
}
