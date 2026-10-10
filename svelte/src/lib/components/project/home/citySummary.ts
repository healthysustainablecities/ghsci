// The Overview's city summary: the published catalog's region grains joined to
// the project's whole-city figures, grouped by topic.
import type { CityFigure } from '#lib/api/citySummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';

export type CityTile = {
	key: string;
	label: string;
	summary: string;
	value: number;
	unit: string;
	reference: CityFigure['reference'];
};

/** Topics in catalog order, City profile first: who the city is, then how it
 *  does. A metric shows when its region figure exists. */
export function citySections(
	metrics: readonly PublishedMetric[],
	figures: readonly CityFigure[]
): { label: string; tiles: CityTile[] }[] {
	const bySlug = new Map(figures.map((figure) => [figure.slug, figure]));
	const sections = new Map<string, CityTile[]>([['City profile', []]]);
	for (const metric of metrics) {
		const grain = metric.grains.find((g) => g.grain === 'region');
		const figure = grain && bySlug.get(grain.slug);
		if (!grain || !figure) continue;
		const tiles = sections.get(metric.topic_label) ?? [];
		tiles.push({
			key: metric.key,
			label: metric.label,
			summary: metric.summary,
			value: figure.value,
			unit: grain.unit_label,
			reference: figure.reference
		});
		sections.set(metric.topic_label, tiles);
	}
	return [...sections]
		.filter(([, tiles]) => tiles.length)
		.map(([label, tiles]) => ({ label, tiles }));
}
