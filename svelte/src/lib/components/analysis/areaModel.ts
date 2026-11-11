// What the Areas panel and the map read of the area summary. Pure.
//
// What a colour says: how the people living in this area score on one measure, read
// against the whole city where the city has the same figure. So only per-person,
// per-point and per-km² figures can be chosen: a count, a population or an extent on
// polygons of unequal size paints their size. The server marks the figures with a
// region twin, which bring the city figure and the catalog's copy; the rest (the
// walkability index the report maps, its z-scores, the sample-point means) come under
// their own name and unit, with no city figure. And the classes are pinned, whatever the reader's map
// preference: quantiles over eight areas would colour by rank, spreading 71.0 to 71.7
// across the whole ramp. Percentages keep the city map's 0-100 ruler; the rest are
// five equal bands between the lowest area and the highest.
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
import { csvCell } from '#lib/components/compare/compare.js';

const POPULATION = 'area_population';
/** Units of figures that grow with the area's size: never a colour. */
const EXTENSIVE_UNITS: ReadonlySet<string> = new Set(['count', 'people', 'km2']);
const EQUAL_BANDS: Classification = { method: 'equal', classes: 5 };

export type AreaMeasure = {
	slug: string;
	/** The region figure this is the twin of; null for a figure only areas have. */
	regionSlug: string | null;
	label: string;
	unit: string | null;
	unitLabel: string;
	/** The region's own figure, to read the areas against. */
	cityValue: number | null;
};

export type AreaRow = {
	id: string;
	name: string;
	value: number | null;
	people: number | null;
	/** The share of the area as uploaded that lies inside the study region. */
	analysedShare: number;
};

/** What the map needs to paint the areas. */
export type AreaFrame = {
	summary: AreaSummary;
	measure: AreaMeasure;
	scale: ChoroplethScale;
};

const figure = (properties: Record<string, unknown>, slug: string): number | null => {
	const value = properties[slug];
	return typeof value === 'number' ? value : null;
};

/** The measures the published areas can be read by: the region twins in catalog
 *  order, then the figures without a twin in the summary's order. */
export function areaMeasures(
	summary: AreaSummary | undefined,
	metrics: readonly PublishedMetric[],
	cityFigures: readonly { slug: string; value: number }[]
): AreaMeasure[] {
	const indicators = summary?.indicators ?? [];
	const twins = new Map(
		indicators.flatMap((item) => (item.region_slug ? [[item.region_slug, item] as const] : []))
	);
	const city = new Map(cityFigures.map((item) => [item.slug, item.value]));
	const twinned = metrics.flatMap((metric) => {
		const region = metric.grains.find((grain) => grain.grain === 'region');
		const twin = region && twins.get(region.slug);
		if (!region || !twin) return [];
		return [
			{
				slug: twin.slug,
				regionSlug: region.slug,
				label: metric.label,
				unit: twin.unit ?? null,
				unitLabel: region.unit_label,
				cityValue: city.get(region.slug) ?? null
			}
		];
	});
	const copy = new Map(
		metrics.flatMap((metric) =>
			metric.grains.map((grain) => [grain.slug, { label: metric.label, grain }] as const)
		)
	);
	const own = indicators.flatMap((item) => {
		if (item.region_slug || EXTENSIVE_UNITS.has(item.unit ?? '')) return [];
		const catalog = copy.get(item.slug);
		return [
			{
				slug: item.slug,
				regionSlug: null,
				label: catalog?.label ?? item.name,
				unit: item.unit ?? null,
				unitLabel: catalog?.grain.unit_label ?? item.unit ?? '',
				cityValue: null
			}
		];
	});
	return [...twinned, ...own];
}

/** One row per area: by `slug` highest first, areas without a value last. Without a
 *  measure, the file's order. */
export function areaRows(summary: AreaSummary | undefined, slug: string | null): AreaRow[] {
	const rows = (summary?.features ?? []).map((feature) => {
		const properties = feature.properties as Record<string, unknown>;
		return {
			id: String(feature.id),
			name: String(properties.name ?? ''),
			value: slug ? figure(properties, slug) : null,
			people: figure(properties, POPULATION),
			analysedShare: figure(properties, 'analysed_share') ?? 1
		};
	});
	return slug ? rows.sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity)) : rows;
}

/** The classes of a measure over the areas; `ramp` of `classes` colours. */
export function areaScale(
	rows: readonly AreaRow[],
	unit: string | null | undefined,
	ramp: (classes: number) => readonly string[]
): ChoroplethScale {
	const fixed = fixedScaleFor(unit);
	const classification = fixed?.classification ?? EQUAL_BANDS;
	const values = rows.flatMap((row) => (row.value === null ? [] : [row.value]));
	return choroplethScale(values, classification, ramp(classification.classes), fixed?.domain);
}

/** The areas and people in each class. The map's `step`: a value at a break is in
 *  the class above it. */
export function areaTally(rows: readonly AreaRow[], scale: ChoroplethScale): ClassTally {
	const cells = scale.colors.map(() => 0);
	const population = scale.colors.map(() => 0);
	for (const row of rows) {
		if (row.value === null) continue;
		const index = bisectRight(scale.breaks, row.value);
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
