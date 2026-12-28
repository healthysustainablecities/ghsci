// What the Areas panel and the map read of the area summary. Pure.
//
// What a colour says: how the people living in this area score on one measure, read
// against the whole city where the city has the same figure. The server marks the figures
// the panel may offer with the slug whose catalog copy reads them (`copy_slug`): the
// per-person and per-km² figures, which read against their region twin, and the figures
// the report maps, which read as the grid indicator the map shows. A count, a population
// or an extent is never offered: on polygons of unequal size it paints their size. And
// the classes are pinned, whatever the reader's map preference: quantiles over eight
// areas would colour by rank, spreading 71.0 to 71.7 across the whole ramp. Percentages keep the city map's 0-100 ruler; the rest are
// equal bands between the lowest area and the highest.
import { bisectRight } from 'd3-array';
import type { AreaSummary } from '#lib/api/areaSummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';
import {
	choroplethScale,
	fixedScaleFor,
	type ChoroplethScale,
	type Classification,
	type ClassTally
} from '#lib/choropleth/index.js';
import { CLASSES } from '#lib/colours/index.js';
import { csvCell } from '#lib/components/compare/compare.js';

const POPULATION = 'area_population';
const EQUAL_BANDS: Classification = { method: 'equal', classes: CLASSES };

export type AreaMeasure = {
	slug: string;
	/** The published metric it is the areas' figure of: what it is coloured as. */
	key: string;
	topic: string;
	label: string;
	unit: string | null;
	unitLabel: string;
	/** The region's own figure, to read the areas against; null without a twin. */
	cityValue: number | null;
};

export type AreaRow = {
	id: string;
	name: string;
	value: number | null;
	/** Its walk is past the search: there is no figure, but it is farther than any. */
	beyond: boolean;
	people: number | null;
	/** The share of the area as uploaded that lies inside the study region. */
	analysedShare: number;
};

/** What the map needs to paint the areas. */
export type AreaFrame = {
	summary: AreaSummary;
	measure: AreaMeasure;
	scale: ChoroplethScale;
	/** How a value reads, unit included; by default in the measure's unit. */
	format?: (value: number) => string;
};

const figure = (properties: Record<string, unknown>, slug: string): number | null => {
	const value = properties[slug];
	return typeof value === 'number' ? value : null;
};

/** The measures the published areas can be read by, in catalog order: each figure the
 *  server gives reader copy, in the words of its `copy_slug`. */
export function areaMeasures(
	summary: AreaSummary | undefined,
	metrics: readonly PublishedMetric[],
	cityFigures: readonly { slug: string; value: number }[]
): AreaMeasure[] {
	const offered = new Map(
		(summary?.indicators ?? []).flatMap((item) =>
			item.copy_slug ? [[item.copy_slug, item] as const] : []
		)
	);
	const city = new Map(cityFigures.map((item) => [item.slug, item.value]));
	return metrics.flatMap((metric) =>
		metric.grains.flatMap((grain) => {
			const area = offered.get(grain.slug);
			if (!area) return [];
			return [
				{
					slug: area.slug,
					key: metric.key,
					topic: metric.topic,
					label: metric.label,
					unit: area.unit ?? null,
					unitLabel: grain.unit_label,
					cityValue: area.region_slug ? (city.get(area.region_slug) ?? null) : null
				}
			];
		})
	);
}

/** One row per area: by `slug` highest first, areas without a value last. Without a
 *  measure, the file's order. With `horizon` the values are walks searched that far:
 *  nearest first, and one past it is `beyond`. */
export function areaRows(
	summary: AreaSummary | undefined,
	slug: string | null,
	horizon: number | null = null
): AreaRow[] {
	const read = (feature: AreaSummary['features'][number]) =>
		slug ? figure(feature.properties as Record<string, unknown>, slug) : null;
	const features = [...(summary?.features ?? [])];
	const order = horizon === null ? -1 : 1;
	const rank = (feature: (typeof features)[number]) => read(feature) ?? order * Infinity;
	if (slug) features.sort((a, b) => order * (rank(a) - rank(b)));
	return features.map((feature) => {
		const properties = feature.properties as Record<string, unknown>;
		const value = read(feature);
		const beyond = horizon !== null && value !== null && value > horizon;
		return {
			id: String(feature.id),
			name: String(properties.name ?? ''),
			value: beyond ? null : value,
			beyond,
			people: figure(properties, POPULATION),
			analysedShare: figure(properties, 'analysed_share') ?? 1
		};
	});
}

/** The classes of a measure over the areas; `ramp` of `classes` colours, `range` the
 *  limits the metric sets itself. */
export function areaScale(
	rows: readonly AreaRow[],
	unit: string | null | undefined,
	ramp: (classes: number) => readonly string[],
	range: readonly [number, number] | null = null
): ChoroplethScale {
	const fixed = fixedScaleFor(unit, range);
	const classification = fixed?.classification ?? EQUAL_BANDS;
	const values = rows.flatMap((row) => (row.value === null ? [] : [row.value]));
	return {
		...choroplethScale(values, classification, ramp(classification.classes), fixed?.domain),
		...fixed?.ends
	};
}

/** The areas and people in each class. The map's `step`: a value at a break is in
 *  the class above it, and a walk past the search in the last. */
export function areaTally(rows: readonly AreaRow[], scale: ChoroplethScale): ClassTally {
	const cells = scale.colors.map(() => 0);
	const population = scale.colors.map(() => 0);
	for (const row of rows) {
		if (row.value === null && !row.beyond) continue;
		const index = bisectRight(scale.breaks, row.value ?? Infinity);
		cells[index] += 1;
		population[index] += row.people ?? 0;
	}
	return { breaks: scale.breaks, cells, population };
}

/** A name out of the user's file, kept from opening as a spreadsheet formula. */
const plainText = (name: string) => (/^[=+\-@\t\r]/.test(name) ? `'${name}` : name);

/** Every figure of every area: a row per area, a column per indicator slug. */
export function areaCsv(summary: AreaSummary): string {
	const slugs = summary.indicators.map((item) => item.slug);
	const lines = [
		['name', 'analysed_share', ...slugs],
		...summary.features.map((feature) => {
			const properties = feature.properties as Record<string, unknown>;
			return [
				plainText(String(properties.name ?? '')),
				String(properties.analysed_share ?? ''),
				...slugs.map((slug) => String(figure(properties, slug) ?? ''))
			];
		})
	];
	return lines.map((line) => line.map(csvCell).join(',')).join('\n') + '\n';
}
