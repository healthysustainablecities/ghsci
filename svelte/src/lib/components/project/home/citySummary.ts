// The city's own facts for the project card: the published catalog's names joined to
// the project's whole-city figures.
import type { CityFigure } from '#lib/api/citySummary.js';
import type { ProjectMetric } from '#lib/api/metrics.js';

export type CityFact = { key: string; label: string; value: number; unit: string };

/** What the project card states about the city itself, in this order. */
const CARD_FACTS = ['region_population', 'region_area_sqkm', 'pop_per_sqkm', 'intersection_count'];

/** The card's facts about the city, each shown only when the city has it. */
export function cityFacts(
	metrics: readonly ProjectMetric[],
	figures: readonly CityFigure[]
): CityFact[] {
	const values = new Map(figures.map((figure) => [figure.slug, figure.value]));
	return CARD_FACTS.flatMap((slug) => {
		// The card describes the city: a hidden figure stays on it, an off one has no
		// current result to state.
		const metric = metrics.find(
			(each) => each.display !== 'off' && each.grains.some((g) => g.slug === slug)
		);
		const grain = metric?.grains.find((g) => g.slug === slug);
		const value = values.get(slug);
		return metric && grain && value !== undefined
			? [{ key: metric.key, label: metric.label, value, unit: grain.unit_label }]
			: [];
	});
}
