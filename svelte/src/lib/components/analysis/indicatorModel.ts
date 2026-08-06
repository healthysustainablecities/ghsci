// The Analysis view's metric model: the published catalog joined to this project's
// per-slug results.
//
// One model, one list. The page used to derive "which metrics are pickable" twice —
// once for the rail's catalog list and once for the map picker, over different item
// sets and with different predicates — so a computed non-numeric metric could list
// in the picker and then silently do nothing when clicked.
//
// The two slots below mirror the two portal grains, which have different ROLES
// rather than being alternatives: `grid_cell` paints the choropleth, `region` is
// the city figure in the City summary tab. That is why there is no "options" list
// and no default-grain helper — a metric paints, or reports a city number, or both.
import type { IndicatorListItem } from '$lib/api/indicators';
import { isViewableResultItem } from '$lib/api/indicators';
import type { PublishedMetric } from '$lib/api/metrics';

/** One grain of a metric, resolved to the project's result for it. Not exported —
 *  it is reachable as `PickableMetric['paint']`, and nothing outside needs the name. */
type MetricSurface = {
	item: IndicatorListItem;
	/** Reader-facing grain name from the catalog ("Map grid", "Whole city"). */
	grainLabel: string;
	/** How this figure was formed, in words — the City summary's method line. */
	basisNote: string;
};

export type PickableMetric = {
	key: string;
	label: string;
	summary: string;
	unitLabel: string;
	topicLabel: string;
	/** The choropleth surface, when computed and numeric. Null for city-only metrics. */
	paint: MetricSurface | null;
	/** The city figure, when computed and numeric. Null when the metric has none. */
	kpi: MetricSurface | null;
};

/** Join the published catalog to this project's indicator listing.
 *
 *  Keeps a metric when either slot resolved: a city-only metric (city population,
 *  street intersections) is pickable and simply paints nothing. Drops a metric whose
 *  results are absent or non-numeric — the check that was missing from the picker. */
export function buildPickableMetrics(
	metrics: readonly PublishedMetric[],
	items: readonly IndicatorListItem[]
): PickableMetric[] {
	const bySlug = new Map(items.map((item) => [item.slug, item]));

	const surface = (grain: PublishedMetric['grains'][number]): MetricSurface | null => {
		const item = bySlug.get(grain.slug);
		if (!item || !isViewableResultItem(item)) return null;
		return { item, grainLabel: grain.label, basisNote: grain.basis_note };
	};

	const pickable: PickableMetric[] = [];
	for (const metric of metrics) {
		const paint = metric.grains.find((g) => g.grain === 'grid_cell');
		const kpi = metric.grains.find((g) => g.grain === 'region');
		const resolved: PickableMetric = {
			key: metric.key,
			label: metric.label,
			summary: metric.summary,
			unitLabel: metric.unit_label,
			topicLabel: metric.topic_label,
			paint: paint ? surface(paint) : null,
			kpi: kpi ? surface(kpi) : null
		};
		if (resolved.paint || resolved.kpi) pickable.push(resolved);
	}
	// Catalog order is the backend's (topic, then label) — preserved, not re-sorted.
	return pickable;
}

export function finiteIndicatorValues(
	values: Record<string, number | null>
): Record<string, number> {
	return Object.fromEntries(
		Object.entries(values).filter(
			(entry): entry is [string, number] =>
				typeof entry[1] === 'number' && Number.isFinite(entry[1])
		)
	);
}
