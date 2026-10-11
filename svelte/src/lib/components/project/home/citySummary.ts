// The Overview's city summary: the published catalog's region grains joined to
// the project's whole-city figures, grouped by topic, and each share that has a
// 25-city reference placed among those cities.
import type { CityFigure } from '#lib/api/citySummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';
import * as m from '#lib/paraglide/messages.js';
import { cityProfileFirst } from '#lib/components/indicators/families.js';

type CityReference = NonNullable<CityFigure['reference']>;

/** Where a share sits among the 25 reference cities: the quartile it reaches,
 *  cut at the reference's own p25 / p50 / p75 (the values the spatial report
 *  draws). */
export type Rank = 'top' | 'above' | 'below' | 'bottom';

export const RANKS: readonly Rank[] = ['top', 'above', 'below', 'bottom'];

// Getters: a message resolves when read, once the app's language is known.
export const RANK_LABELS: Record<Rank, string> = {
	get top() {
		return m.rank_top();
	},
	get above() {
		return m.rank_above();
	},
	get below() {
		return m.rank_below();
	},
	get bottom() {
		return m.rank_bottom();
	}
};

export function rankOf(value: number, reference: CityReference): Rank {
	if (value >= reference.p75) return 'top';
	if (value >= reference.p50) return 'above';
	if (value >= reference.p25) return 'below';
	return 'bottom';
}

export type CityTile = {
	key: string;
	label: string;
	summary: string;
	value: number;
	unit: string;
	/** A 0–100 share, drawn as a bar. */
	share: boolean;
	reference: CityFigure['reference'];
	rank: Rank | null;
};

export type CitySection = { topic: string; label: string; tiles: CityTile[] };

/** The catalog spells every share's unit with a leading '%' ("% with access",
 *  "% of people"); counts, densities and scores never do. */
const isShare = (unit: string) => unit.trimStart().startsWith('%');

/** Topics in catalog order, City profile first: who the city is, then how it
 *  does. A metric shows when its region figure exists. */
export function citySections(
	metrics: readonly PublishedMetric[],
	figures: readonly CityFigure[]
): CitySection[] {
	const bySlug = new Map(figures.map((figure) => [figure.slug, figure]));
	const sections = new Map<string, CitySection>();
	for (const metric of metrics) {
		const grain = metric.grains.find((g) => g.grain === 'region');
		const figure = grain && bySlug.get(grain.slug);
		if (!grain || !figure) continue;
		const section = sections.get(metric.topic) ?? {
			topic: metric.topic,
			label: metric.topic_label,
			tiles: []
		};
		section.tiles.push({
			key: metric.key,
			label: metric.label,
			summary: metric.summary,
			value: figure.value,
			unit: grain.unit_label,
			share: isShare(grain.unit_label),
			reference: figure.reference,
			rank: figure.reference ? rankOf(figure.value, figure.reference) : null
		});
		sections.set(metric.topic, section);
	}
	return cityProfileFirst([...sections.values()]);
}

/** How many ranked shares reach each quartile; null when none is ranked. */
export function rankCounts(sections: readonly CitySection[]): Record<Rank, number> | null {
	const counts: Record<Rank, number> = { top: 0, above: 0, below: 0, bottom: 0 };
	let ranked = 0;
	for (const tile of sections.flatMap((section) => section.tiles)) {
		if (!tile.rank) continue;
		counts[tile.rank] += 1;
		ranked += 1;
	}
	return ranked ? counts : null;
}

export type HeadlineFigure = { key: string; label: string; value: number; unit: string };

/** The four figures the project card leads with, in this order, each shown only
 *  when the city has it. The study area's size is already in the card's meta. */
const HEADLINE: readonly { slug: string; label: string; unit: string }[] = [
	{ slug: 'region_population', label: 'Population', unit: 'people' },
	{ slug: 'pop_walkability', label: 'Walkability', unit: 'relative' },
	{ slug: 'pop_daily_living', label: 'Daily needs nearby', unit: 'of 3' },
	{ slug: 'pop_pct_access_500m_pt_any_score', label: 'Near public transport', unit: '%' }
];

export function headlineFigures(figures: readonly CityFigure[]): HeadlineFigure[] {
	const bySlug = new Map(figures.map((figure) => [figure.slug, figure.value]));
	return HEADLINE.flatMap(({ slug, label, unit }) => {
		const value = bySlug.get(slug);
		return value === undefined ? [] : [{ key: slug, label, value, unit }];
	});
}
