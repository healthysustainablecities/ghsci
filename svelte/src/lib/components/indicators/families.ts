// One vocabulary groups the indicators everywhere: an indicator's catalog `category`
// is its topic (backend `Topic`), and the server's `/catalog/enums` `topics` give each
// topic's heading, in the reader's language, and its order. Only the icons live here.
import {
	Bus,
	LayoutGrid,
	MapPin,
	Footprints,
	Boxes,
	Building2,
	Store,
	Trees
} from '@lucide/svelte';
import type { Component } from 'svelte';
import * as m from '#lib/paraglide/messages.js';

/** A topic of `/catalog/enums`, which lists them in display order. */
export type Topic = { key: string; label: string };

/** An indicator's topic card, the same in Settings › Indicators and the run timeline. */
export type TopicCard = { family: string; label: string; icon: Component; rank: number };

/** The card of a catalog `category`: its topic's heading and place in `topics`, or
 *  the `other` card, ranked last, for a null or unknown category. */
export function topicCard(
	category: string | null | undefined,
	topics: readonly Topic[]
): TopicCard {
	const rank = topics.findIndex((topic) => topic.key === category);
	if (rank === -1)
		return { family: 'other', label: m.indicator_family_other(), icon: Boxes, rank: topics.length };
	const { key, label } = topics[rank];
	return { family: key, label, icon: topicIcon(key), rank };
}

// The grouping the Analysis Indicators list, the Overview's city summary and the
// cards above share, so a topic looks the same wherever it appears. Anything new
// gets the neutral glyph rather than no icon.
const TOPIC_ICONS: Record<string, Component> = {
	access: MapPin,
	walkability: Footprints,
	density: LayoutGrid,
	destinations: Store,
	city_profile: Building2,
	green_space: Trees,
	// Not a catalog topic: the Overview splits public transport out of `access`
	// (citySummary.ts), since it alone has sources of its own (mapped, timetabled).
	public_transport: Bus
};

export const topicIcon = (topic: string): Component => TOPIC_ICONS[topic] ?? Boxes;

/** Topics in catalog order, City profile first: who the city is, then how it does
 *  (the Overview's and the comparison's order). */
export const cityProfileFirst = <T extends { topic: string }>(sections: T[]): T[] =>
	sections.sort((a, b) => Number(b.topic === 'city_profile') - Number(a.topic === 'city_profile'));
