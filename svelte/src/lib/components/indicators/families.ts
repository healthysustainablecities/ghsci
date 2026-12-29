// One vocabulary groups the indicators everywhere: an indicator's catalog `category`
// is its topic (backend `Topic`), and the server's `/catalog/enums` `topics` give each
// topic's heading, in the reader's language, and its order. Only the icons live here.
import { MapPin, Footprints, Boxes, Building2, Leaf, Thermometer } from '@lucide/svelte';
import type { Component } from 'svelte';
import type { PublishedMetric } from '#lib/api/metrics.js';
import * as m from '#lib/paraglide/messages.js';

/** A topic of `/catalog/enums`, which lists them in display order. */
export type Topic = { key: string; label: string };

/** An indicator's topic card, in the run timeline. */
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

// Shared by every list of indicators, so a topic looks the same wherever it appears.
// Anything new gets the neutral glyph rather than no icon.
const TOPIC_ICONS: Record<string, Component> = {
	access: MapPin,
	walkability: Footprints,
	green_space: Leaf,
	urban_heat: Thermometer,
	city_profile: Building2
};

export const topicIcon = (topic: string): Component => TOPIC_ICONS[topic] ?? Boxes;

/** Where a metric stands in a list, and its name there. */
export type Placed = {
	shortLabel: string;
	topic: string;
	topicLabel: string;
	/** Null directly under the topic. */
	group: string | null;
	groupLabel: string | null;
};

export const placeOf = (metric: PublishedMetric): Placed => ({
	shortLabel: metric.short_label,
	topic: metric.topic,
	topicLabel: metric.topic_label,
	group: metric.group,
	groupLabel: metric.group_label
});

export type MetricGroup<T> = { group: string | null; label: string | null; items: T[] };
export type MetricTopic<T> = { topic: string; label: string; groups: MetricGroup<T>[] };

/** The topics and groups of `items`, in the order given: the catalog's. */
export const metricGroups = <T extends Placed>(items: readonly T[]): MetricTopic<T>[] =>
	[...Map.groupBy(items, ({ topic }) => topic)].map(([topic, own]) => ({
		topic,
		label: own[0].topicLabel,
		groups: [...Map.groupBy(own, ({ group }) => group)].map(([group, members]) => ({
			group,
			label: members[0].groupLabel,
			items: members
		}))
	}));

/** Topics in catalog order, City profile first: who the city is, then how it does
 *  (the comparison's order). */
export const cityProfileFirst = <T extends { topic: string }>(sections: T[]): T[] =>
	sections.sort((a, b) => Number(b.topic === 'city_profile') - Number(a.topic === 'city_profile'));
