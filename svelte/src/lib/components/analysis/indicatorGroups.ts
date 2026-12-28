// The indicators as list groups, one per topic, in the order the catalog gives:
// the one grouping both the indicator picker and the downloads list use.
import type { ListGroup } from '#lib/components/ui/grouped-list/GroupedList.svelte';
import * as m from '#lib/paraglide/messages.js';
import { topicIcon } from '#lib/components/indicators/families.js';
import { metricsByTopic, type PickableMetric } from './indicatorModel.js';

export function indicatorGroups(metrics: readonly PickableMetric[]): ListGroup<PickableMetric>[] {
	return metricsByTopic(metrics).map((group) => ({
		key: group.topic,
		label: group.label,
		chip: group.topic === 'access' ? m.indicator_topic_access_short() : undefined,
		icon: topicIcon(group.topic),
		items: group.metrics
	}));
}

/** "Access to a fresh food market", under the Access heading, reads "Fresh food market". A
 *  name in another language is left as it is. */
export function shortLabel(label: string): string {
	const s = label.replace(/^Access to (an? |any )?/i, '');
	return s === label ? label : s.charAt(0).toUpperCase() + s.slice(1);
}
