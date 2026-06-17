// Display model for the /indicators page. The catalog is a single unified set —
// one slug per metric, with the legacy/modern method choice expressed as a
// *parameter* (not a separate `__legacy` twin). So a logical indicator is a 1:1
// wrapper over a catalog item; the type is kept as the page's stable display
// shape (family grouping, counts) even though there is no longer any pairing.
import type { Component } from 'svelte';
import type { IndicatorListItem } from '$lib/api/indicators';
import { familyKey, familyLabel, familyIcon, familyRank } from './families';

export type LogicalIndicator = {
	/** Conceptual key = the indicator slug. */
	key: string;
	/** The catalog item this row displays. */
	primary: IndicatorListItem;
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

/** Wrap each catalog item as a logical indicator (1:1). The unified catalog has
 *  no `__legacy` twins to collapse, so this is a straight passthrough kept as the
 *  page's stable display seam. */
export function buildLogicalIndicators(items: IndicatorListItem[]): LogicalIndicator[] {
	return items.map((it) => ({ key: it.slug, primary: it }));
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
