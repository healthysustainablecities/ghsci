// The Overview's city summary: the published catalog's region grains joined to the
// project's whole-city figures. The project card holds the city's own facts; the
// boxes below hold its results, one per catalog topic, each figure the per-person
// one the spatial report prints, and each share with a 25-city reference beside it.
import type { CityFigure } from '#lib/api/citySummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';
import * as m from '#lib/paraglide/messages.js';

export type CityTile = {
	key: string;
	slug: string;
	label: string;
	summary: string;
	value: number;
	unit: string;
	/** The grain's name ("Whole city") and how its figure was formed, for ⓘ. */
	grainLabel: string;
	basis: string;
	/** A 0–100 share, drawn as a bar. */
	share: boolean;
	reference: CityFigure['reference'];
};

export type CitySection = { topic: string; label: string; tiles: CityTile[] };

/** What the project card states about the city itself, in this order. */
const CARD_FACTS = ['region_population', 'region_area_sqkm', 'pop_per_sqkm', 'intersection_count'];

/** Topics with no box of their own on the Overview. */
const OVERVIEW_SKIPS = ['city_profile', 'destinations'];

/** Public transport leaves `access` for a box of its own. Its mapped-stops share
 *  stays in Analysis: "any public transport" already counts mapped stops, and
 *  without a timetable feed the two are the same number. */
const isTransit = (slug: string) => slug.includes('_pt_');
const isMappedStopsOnly = (slug: string) => slug.includes('_pt_osm_');

/** The catalog spells every share's unit with a leading '%' ("% with access",
 *  "% of people"); counts, densities and scores never do. */
const isShare = (unit: string) => unit.trimStart().startsWith('%');

function tile(metric: PublishedMetric, figure: CityFigure): CityTile {
	const grain = metric.grains.find((g) => g.grain === 'region')!;
	return {
		key: metric.key,
		slug: grain.slug,
		label: metric.label,
		summary: metric.summary,
		value: figure.value,
		unit: grain.unit_label,
		grainLabel: grain.label,
		basis: grain.basis_note,
		share: isShare(grain.unit_label),
		reference: figure.reference
	};
}

/** Every metric whose whole-city figure exists, in catalog order. */
function tiles(metrics: readonly PublishedMetric[], figures: readonly CityFigure[]) {
	const bySlug = new Map(figures.map((figure) => [figure.slug, figure]));
	return metrics.flatMap((metric) => {
		const grain = metric.grains.find((g) => g.grain === 'region');
		const figure = grain && bySlug.get(grain.slug);
		return figure
			? [{ topic: metric.topic, topicLabel: metric.topic_label, tile: tile(metric, figure) }]
			: [];
	});
}

/** The card's facts about the city, each shown only when the city has it. */
export function cityFacts(
	metrics: readonly PublishedMetric[],
	figures: readonly CityFigure[]
): CityTile[] {
	const bySlug = new Map(tiles(metrics, figures).map(({ tile }) => [tile.slug, tile]));
	return CARD_FACTS.flatMap((slug) => bySlug.get(slug) ?? []);
}

/** The result boxes, in catalog order with public transport after access.
 *  Left out: City profile (the card states it), the card's facts, the unweighted
 *  `mean_*` twins of the per-person figures, the mapped-stops share, and the
 *  destination figures (an inventory per category: Analysis maps the counts,
 *  Compare lists every whole-city figure). */
export function citySections(
	metrics: readonly PublishedMetric[],
	figures: readonly CityFigure[]
): CitySection[] {
	const sections = new Map<string, CitySection>();
	for (const { topic, topicLabel, tile } of tiles(metrics, figures)) {
		if (OVERVIEW_SKIPS.includes(topic) || CARD_FACTS.includes(tile.slug)) continue;
		if (tile.slug.startsWith('mean_') || isMappedStopsOnly(tile.slug)) continue;
		const transit = topic === 'access' && isTransit(tile.slug);
		const key = transit ? 'public_transport' : topic;
		if (transit && !sections.has('access')) {
			// Keep public transport right after access whichever figure comes first.
			sections.set('access', { topic: 'access', label: topicLabel, tiles: [] });
		}
		const section = sections.get(key) ?? {
			topic: key,
			label: transit ? m.city_summary_public_transport() : topicLabel,
			tiles: []
		};
		section.tiles.push(tile);
		sections.set(key, section);
	}
	return [...sections.values()].filter((section) => section.tiles.length);
}
