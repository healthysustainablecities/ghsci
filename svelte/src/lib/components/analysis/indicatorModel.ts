// The Analysis view's metric model: the published catalog joined to this project's
// per-slug results.
//
// One model, one list. The page used to derive "which metrics are pickable" twice —
// once for the side panel's list and once for the map picker, over different item
// sets and with different predicates — so a computed non-numeric metric could list
// in the picker and then silently do nothing when clicked.
//
// The map paints the `grid_cell` grain only. A metric's `region` grain is a
// whole-city figure with nothing to paint, so it is not part of this list.
import type { WorkspaceIndicatorDescriptor } from '#lib/api/workspace.js';
import type { ProjectMetric } from '#lib/api/metrics.js';

/** One grain of a metric, resolved to the project's result for it. Not exported —
 *  it is reachable as `PickableMetric['paint']`, and nothing outside needs the name. */
type MetricSurface = {
	item: WorkspaceIndicatorDescriptor;
	/** Reader-facing grain name from the catalog ("Map grid", "Whole city"). */
	grainLabel: string;
	/** What this grain's number is, in words. Grain-specific: the access
	 *  families read "% with access" at region grain but "walking
	 *  distance (m)" at grid grain — one phrase cannot describe both. */
	unitLabel: string;
	/** How this figure was formed, in words. */
	basisNote: string;
};

export type PickableMetric = {
	key: string;
	label: string;
	summary: string;
	unitLabel: string;
	topic: string;
	topicLabel: string;
	/** The choropleth surface; a metric without one is not pickable. */
	paint: MetricSurface;
	/** The whole-city figure's slug, when the metric has one. */
	regionSlug: string | null;
	/** The project's choice: a `hidden` metric is painted and downloaded when asked
	 *  for, but the list leaves it out. (`off` metrics are not here at all.) */
	display: 'shown' | 'hidden';
};

/** Join the published catalog to this project's workspace artifacts: the metrics
 *  the map can paint. Drops a metric whose grid result is absent or non-numeric,
 *  and every whole-city-only metric (city population, street intersections). */
export function buildPickableMetrics(
	metrics: readonly ProjectMetric[],
	items: readonly WorkspaceIndicatorDescriptor[]
): PickableMetric[] {
	const bySlug = new Map(items.map((item) => [item.slug, item]));

	const surface = (grain: ProjectMetric['grains'][number]): MetricSurface | null => {
		const item = bySlug.get(grain.slug);
		if (!item || item.value_type !== 'numeric') return null;
		return {
			item,
			grainLabel: grain.label,
			unitLabel: grain.unit_label,
			basisNote: grain.basis_note
		};
	};

	const pickable: PickableMetric[] = [];
	for (const metric of metrics) {
		// Off: not computed, so a result still stored is stale and never offered.
		if (metric.display === 'off') continue;
		const grain = metric.grains.find((g) => g.grain === 'grid_cell');
		const paint = grain ? surface(grain) : null;
		if (!paint) continue;
		pickable.push({
			key: metric.key,
			label: metric.label,
			summary: metric.summary,
			unitLabel: metric.unit_label,
			topic: metric.topic,
			topicLabel: metric.topic_label,
			paint,
			regionSlug: metric.grains.find((g) => g.grain === 'region')?.slug ?? null,
			display: metric.display
		});
	}
	// Catalog order is the backend's (topic, then label) — preserved, not re-sorted.
	return pickable;
}

/** The picker's topics with how many metrics each will offer once a running
 *  indicator set publishes: a metric counts when its map grain is among the
 *  scheduled slugs, so a project without transit data is not promised transit
 *  metrics. Catalog order (topic, then label) is kept. */
export function upcomingTopics(
	metrics: readonly ProjectMetric[],
	/** The run's scheduled steps; null = every metric (the never-run preview). */
	scheduled: ReadonlySet<string> | null
): { topic: string; label: string; count: number }[] {
	const topics = new Map<string, { topic: string; label: string; count: number }>();
	for (const metric of metrics) {
		if (
			metric.display !== 'shown' ||
			!metric.grains.some(
				(grain) => grain.grain === 'grid_cell' && (!scheduled || scheduled.has(grain.slug))
			)
		)
			continue;
		const entry = topics.get(metric.topic) ?? {
			topic: metric.topic,
			label: metric.topic_label,
			count: 0
		};
		entry.count += 1;
		topics.set(metric.topic, entry);
	}
	return [...topics.values()];
}

/** The picker's metrics in their topics, filtered by a search over label and
 *  summary — the words a reader knows are rarely the ones in the title. */
export function metricsByTopic(
	metrics: readonly PickableMetric[],
	query: string
): { topic: string; label: string; metrics: PickableMetric[] }[] {
	const needle = query.trim().toLowerCase();
	const groups = new Map<string, { topic: string; label: string; metrics: PickableMetric[] }>();
	for (const metric of metrics) {
		if (
			needle &&
			!metric.label.toLowerCase().includes(needle) &&
			!metric.summary.toLowerCase().includes(needle)
		)
			continue;
		const group = groups.get(metric.topic) ?? {
			topic: metric.topic,
			label: metric.topicLabel,
			metrics: []
		};
		group.metrics.push(metric);
		groups.set(metric.topic, group);
	}
	return [...groups.values()];
}
