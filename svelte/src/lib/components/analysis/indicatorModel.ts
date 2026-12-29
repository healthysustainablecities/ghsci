// The Analysis view's metric model: the published catalog joined to this project's
// per-slug results.
//
// The map paints the `grid_cell` grain only. A metric's `region` grain is a
// whole-city figure with nothing to paint, so it is not part of this list.
import type { WorkspaceIndicatorDescriptor } from '#lib/api/workspace.js';
import type { ProjectMetric } from '#lib/api/metrics.js';
import {
	metricGroups,
	placeOf,
	type MetricTopic,
	type Placed
} from '#lib/components/indicators/families.js';

/** One grain of a metric, resolved to the project's result for it. */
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
	/** Neighbouring squares can share a value, as `basisNote` says. */
	sharedSquares?: boolean;
	/** The squares are yes or no: what the two are called, where the metric says. */
	answers?: { yes?: string | null; no?: string | null };
};

export type PickableMetric = Placed & {
	key: string;
	label: string;
	summary: string;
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

	const pickable: PickableMetric[] = [];
	for (const metric of metrics) {
		const grain = metric.grains.find((g) => g.grain === 'grid_cell');
		const item = grain && bySlug.get(grain.slug);
		if (!grain || item?.value_type !== 'numeric') continue;
		pickable.push({
			key: metric.key,
			label: metric.label,
			summary: metric.summary,
			...placeOf(metric),
			paint: {
				item,
				grainLabel: grain.label,
				unitLabel: grain.unit_label,
				basisNote: grain.basis_note,
				...(grain.shared_squares && { sharedSquares: true }),
				...(grain.binary && { answers: { yes: grain.binary_yes, no: grain.binary_no } })
			},
			regionSlug: metric.grains.find((g) => g.grain === 'region')?.slug ?? null,
			display: metric.display
		});
	}
	// Catalog order is the backend's — preserved, not re-sorted.
	return pickable;
}

/** What the list will offer once a running indicator set publishes: a metric counts
 *  when its map grain is among the scheduled slugs, so a project without transit data
 *  is not promised transit metrics. */
export function upcomingTopics(
	metrics: readonly ProjectMetric[],
	/** The run's scheduled steps; null = every metric (the never-run preview). */
	scheduled: ReadonlySet<string> | null
): MetricTopic<Placed & { key: string }>[] {
	return metricGroups(
		metrics
			.filter(
				(metric) =>
					metric.display === 'shown' &&
					metric.grains.some(
						(grain) => grain.grain === 'grid_cell' && (!scheduled || scheduled.has(grain.slug))
					)
			)
			.map((metric) => ({ key: metric.key, ...placeOf(metric) }))
	);
}
