// Display model for the /indicators page. The catalog is a single unified set —
// one slug per metric, with the legacy/modern method choice expressed as a
// *parameter*. So a "row" is just a catalog item; this module only groups items
// into ordered family cards and resolves per-item display state.
import type { Component } from 'svelte';
import type { IndicatorListItem } from '$lib/api/indicators';
import { familyKey, familyLabel, familyIcon, familyRank } from './families';

export type FamilyGroup = {
	key: string;
	label: string;
	icon: Component;
	rows: IndicatorListItem[];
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
			rows.sort((a, b) => a.name.localeCompare(b.name));
			return { key, label: familyLabel(key), icon: familyIcon(key), rows };
		})
		.sort((a, b) => familyRank(a.key) - familyRank(b.key) || a.label.localeCompare(b.label));
}
