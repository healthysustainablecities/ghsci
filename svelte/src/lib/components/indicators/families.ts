// Single source of truth for indicator "families" — the display grouping the
// /indicators page renders. Indicators carry a free-form `category` from the
// catalog; this maps each known category to an ordered, labelled, iconned family
// so ordering/labels live in one place (not scattered across the page markup).
import { Users, LayoutGrid, MapPin, Footprints, Layers, Boxes } from '@lucide/svelte';
import type { Component } from 'svelte';

/** Display order of families, top to bottom. Unknown categories fall through to
 *  the `other` bucket, rendered last. */
export const FAMILY_ORDER = [
	'population',
	'density',
	'accessibility',
	'walkability',
	'aggregation'
] as const;

type FamilyMeta = { label: string; icon: Component; blurb?: string };

export const FAMILY_META: Record<string, FamilyMeta> = {
	population: { label: 'Population', icon: Users, blurb: 'People and population density' },
	density: { label: 'Density', icon: LayoutGrid, blurb: 'Neighbourhood densities' },
	accessibility: {
		label: 'Accessibility',
		icon: MapPin,
		blurb: 'Distance and access to destinations'
	},
	walkability: { label: 'Walkability', icon: Footprints, blurb: 'Composite walkability scores' },
	aggregation: { label: 'Aggregations', icon: Layers, blurb: 'Grid- and city-level rollups' },
	other: { label: 'Other', icon: Boxes }
};

/** Human labels for the spatial grains a metric is materialized at (finest →
 *  coarsest). Shared by the Indicators page (grain children) and the Results
 *  explorer's grain selector. */
export const GRAIN_LABELS: Record<string, string> = {
	sample_point: 'Sample points',
	grid_cell: 'Grid',
	region: 'City'
};

/** Map a catalog `category` to its family key (the `other` bucket for null/unknown). */
export function familyKey(category: string | null | undefined): string {
	const key = (category ?? '').toLowerCase();
	return key in FAMILY_META && key !== 'other' ? key : 'other';
}

export function familyLabel(key: string): string {
	return FAMILY_META[key]?.label ?? key;
}

export function familyIcon(key: string): Component {
	return (FAMILY_META[key] ?? FAMILY_META.other).icon;
}

/** Sort keys by FAMILY_ORDER, with anything unlisted (incl. `other`) last. */
export function familyRank(key: string): number {
	const i = (FAMILY_ORDER as readonly string[]).indexOf(key);
	return i === -1 ? FAMILY_ORDER.length : i;
}
