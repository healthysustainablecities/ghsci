// The backend's topics and groups (`Topic` and `Group` in
// ghsci.indicators._metric_labels), for test catalogues.
const TOPICS = {
	access: 'Access',
	walkability: 'Walkability',
	green_space: 'Vegetation',
	urban_heat: 'Heat',
	city_profile: 'City profile'
};
const GROUPS = {
	food_shops: 'Food shops',
	public_transport: 'Public transport',
	open_space: 'Open space',
	eating_out: 'Eating out',
	density: 'Density',
	streets: 'Streets',
	compared: 'Compared with 25 cities'
};

/** Each topic's stable key by its English heading. */
export const TOPIC_KEYS: Record<string, string> = Object.fromEntries(
	Object.entries(TOPICS).map(([key, label]) => [label, key])
);

/** A metric's topic and group as the API serves them. */
export const servedIn = (topic: keyof typeof TOPICS, group: keyof typeof GROUPS | null = null) => ({
	topic,
	topic_label: TOPICS[topic],
	group,
	group_label: group && GROUPS[group]
});

/** A metric as Analysis lists it. */
export const placed = (
	key: string,
	shortLabel: string,
	topic: keyof typeof TOPICS,
	group: keyof typeof GROUPS | null = null,
	label = shortLabel
) => ({
	key,
	label,
	shortLabel,
	summary: '',
	topic,
	topicLabel: TOPICS[topic],
	group,
	groupLabel: group && GROUPS[group],
	display: 'shown' as const
});
