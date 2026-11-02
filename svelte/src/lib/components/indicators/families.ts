// Single source of truth for indicator "families" — the display grouping the
// /indicators page renders. Indicators carry a free-form `category` from the
// catalog; this maps each known category to an ordered, labelled, iconned family
// so ordering/labels live in one place (not scattered across the page markup).
import {
	Bus,
	Users,
	LayoutGrid,
	Waypoints,
	MapPin,
	Footprints,
	Layers,
	Boxes,
	Building2,
	Store
} from '@lucide/svelte';
import type { Component } from 'svelte';
import { rankIn } from '#lib/utils.js';
import * as m from '#lib/paraglide/messages.js';

/** Display order of families, top to bottom. Unknown categories fall through to
 *  the `other` bucket, rendered last. */
const FAMILY_ORDER = [
	'population',
	'density',
	'urban_form',
	'accessibility',
	'destinations',
	'walkability',
	'aggregation'
] as const;

// `blurb` used to sit here too — written on five entries and read by nothing.
// Labels are messages, read when shown.
type FamilyMeta = { label: () => string; icon: Component };

// Not exported: the three accessors below are the whole interface, and exposing the
// table invited a second lookup path that could disagree with `familyKey`'s fallback.
const FAMILY_META: Record<string, FamilyMeta> = {
	population: { label: m.indicator_family_population, icon: Users },
	density: { label: m.indicator_family_density, icon: LayoutGrid },
	// The catalog's `urban_form` category: study-area extent, street intersections,
	// sample-point counts. Without this entry `familyKey` sent all six to `other`,
	// so the headline city stats rendered in an unlabelled bucket sorted last.
	urban_form: { label: m.indicator_family_urban_form, icon: Waypoints },
	accessibility: { label: m.indicator_family_accessibility, icon: MapPin },
	destinations: { label: m.indicator_family_destinations, icon: Store },
	walkability: { label: m.indicator_family_walkability, icon: Footprints },
	aggregation: { label: m.indicator_family_aggregation, icon: Layers },
	other: { label: m.indicator_family_other, icon: Boxes }
};

/** Map a catalog `category` to its family key (the `other` bucket for null/unknown). */
export function familyKey(category: string | null | undefined): string {
	const key = (category ?? '').toLowerCase();
	return key in FAMILY_META && key !== 'other' ? key : 'other';
}

export function familyLabel(key: string): string {
	return FAMILY_META[key]?.label() ?? key;
}

export function familyIcon(key: string): Component {
	return (FAMILY_META[key] ?? FAMILY_META.other).icon;
}

/** Sort keys by FAMILY_ORDER, with anything unlisted (incl. `other`) last. */
export const familyRank = (key: string): number => rankIn(FAMILY_ORDER, key);

// The portal catalog's topics, by their key (backend `TOPICS`), the grouping the
// Analysis Indicators list and the Overview's city summary share, so a topic looks
// the same wherever it appears and in every language. Anything new gets the
// neutral glyph rather than no icon.
const TOPIC_ICONS: Record<string, Component> = {
	access: MapPin,
	walkability: Footprints,
	density: LayoutGrid,
	destinations: Store,
	city_profile: Building2,
	// Not a catalog topic: the Overview splits public transport out of `access`
	// (citySummary.ts), since it alone has sources of its own (mapped, timetabled).
	public_transport: Bus
};

export const topicIcon = (topic: string): Component => TOPIC_ICONS[topic] ?? Boxes;

/** Topics in catalog order, City profile first: who the city is, then how it does
 *  (the Overview's and the comparison's order). */
export const cityProfileFirst = <T extends { topic: string }>(sections: T[]): T[] =>
	sections.sort((a, b) => Number(b.topic === 'city_profile') - Number(a.topic === 'city_profile'));
