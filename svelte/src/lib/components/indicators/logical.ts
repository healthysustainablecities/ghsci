// Display model for the per-SLUG surfaces: indicator settings and status badges.
// The catalog is a single unified set — one slug per metric, with the legacy/modern
// method choice expressed as a *parameter* — so a "row" here is just a catalog item,
// and this module only groups items into ordered family cards and resolves per-item
// display state.
//
// The Analysis view does NOT use this. It is metric-oriented, not slug-oriented:
// see `components/analysis/indicatorModel.ts`, which joins the published catalog
// into one row per concept. Settings genuinely needs the slug list, because
// parameters live on individual slugs (a walk threshold on the score, a snapping
// rule on the distance producer, percent-vs-fraction on the grid rollup).
import type { Component } from 'svelte';
import type { IndicatorListItem } from '#lib/api/indicators.js';
import { topicCard, type Topic, type TopicCard } from './families';
import { compareText } from '#lib/utils.js';

export type FamilyGroup = {
	key: string;
	label: string;
	icon: Component;
	rows: IndicatorListItem[];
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

/** Bucket catalog items into topic groups, in `topics` order (`/catalog/enums`). */
export function groupByFamily(items: IndicatorListItem[], topics: readonly Topic[]): FamilyGroup[] {
	const groups = new Map<string, { card: TopicCard; rows: IndicatorListItem[] }>();
	for (const it of items) {
		const card = topicCard(it.category, topics);
		const group = groups.get(card.family);
		if (group) group.rows.push(it);
		else groups.set(card.family, { card, rows: [it] });
	}
	return [...groups.values()]
		.sort((a, b) => a.card.rank - b.card.rank)
		.map(({ card, rows }) => {
			// Run order: producers before the composites/rollups that consume them
			// (backend `execution_order`), tie-broken by name.
			rows.sort((a, b) => a.execution_order - b.execution_order || compareText(a.name, b.name));
			return { key: card.family, label: card.label, icon: card.icon, rows };
		});
}
