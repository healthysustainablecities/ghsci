// The city comparison: the published catalog's region grains, one row per
// whole-city measure, one value per city.
import type { CitySummary } from '#lib/api/citySummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';
import { cityProfileFirst } from '#lib/components/indicators/families.js';
import * as m from '#lib/paraglide/messages.js';

/** One topic of a comparison. */
export type TopicSection<Row> = { topic: string; label: string; rows: Row[] };

/** What a table says of a measure: its name there, and the heading it stands under. */
export type RowName = { key: string; label: string; shortLabel: string; group: string | null };

/** The name of `metric` in a table; `label`, in full, is the files'. */
export const rowName = ({ key, label, short_label, group_label }: PublishedMetric): RowName => ({
	key,
	label,
	shortLabel: short_label,
	group: group_label
});

type CompareRow = RowName & {
	unit: string;
	/** A percentage share: drawn as a bar on one 0–100 scale. */
	share: boolean;
	values: (number | null)[];
	/** The city with the highest share; null for counts and areas, where the
	 *  highest is not better, and with fewer than two values to compare. */
	best: number | null;
};

/** One row per measure of the catalog, grouped by topic in catalog order, City profile
 *  first (the Overview's order). A measure `rowOf` has nothing for is left out. */
export function byTopic<Row>(
	metrics: readonly PublishedMetric[],
	rowOf: (metric: PublishedMetric) => Row | null
): TopicSection<Row>[] {
	const sections = new Map<string, TopicSection<Row>>();
	for (const metric of metrics) {
		const row = rowOf(metric);
		if (!row) continue;
		const { topic, topic_label: label } = metric;
		if (!sections.has(topic)) sections.set(topic, { topic, label, rows: [] });
		sections.get(topic)!.rows.push(row);
	}
	return cityProfileFirst([...sections.values()]);
}

/** A measure shows when at least one city has it. */
export function compareSections(
	metrics: readonly PublishedMetric[],
	summaries: readonly (CitySummary | null)[]
): TopicSection<CompareRow>[] {
	const cities = summaries.map(
		(summary) => new Map((summary?.figures ?? []).map((f) => [f.slug, f.value]))
	);
	return byTopic(metrics, (metric) => {
		const grain = metric.grains.find((g) => g.grain === 'region');
		if (!grain) return null;
		const values = cities.map((city) => city.get(grain.slug) ?? null);
		const present = values.filter((value) => value !== null);
		if (!present.length) return null;
		const share = grain.unit_label.startsWith('%');
		const best = share && present.length > 1 ? values.indexOf(Math.max(...present)) : null;
		return { ...rowName(metric), unit: grain.unit_label, share, values, best };
	});
}

/** One CSV field, quoted when it has to be. */
export const csvCell = (text: string) =>
	/[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;

export const csvText = (lines: readonly string[][]) =>
	lines.map((line) => line.map(csvCell).join(',')).join('\n') + '\n';

/** The comparison as CSV: topic, measure and unit, then one column per city. */
export function compareCsv(
	sections: readonly { label: string; rows: readonly CompareRow[] }[],
	cities: readonly string[]
): string {
	const lines = [
		[m.compare_csv_topic(), m.compare_snapshots_measure(), m.compare_csv_unit(), ...cities]
	];
	for (const section of sections) {
		for (const row of section.rows) {
			lines.push([
				section.label,
				row.label,
				row.unit,
				...row.values.map((value) => (value === null ? '' : String(value)))
			]);
		}
	}
	return csvText(lines);
}
