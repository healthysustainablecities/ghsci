// The city comparison: the published catalog's region grains, one row per
// whole-city measure, one value per city.
import type { CitySummary } from '#lib/api/citySummary.js';
import type { PublishedMetric } from '#lib/api/metrics.js';
import { cityProfileFirst } from '#lib/components/indicators/families.js';

export type CompareSection = { topic: string; label: string; rows: CompareRow[] };

export type CompareRow = {
	key: string;
	label: string;
	unit: string;
	/** A percentage share: drawn as a bar on one 0–100 scale. */
	share: boolean;
	values: (number | null)[];
	/** The city with the highest share; null for counts and areas, where the
	 *  highest is not better, and with fewer than two values to compare. */
	best: number | null;
};

/** Rows grouped by topic in catalog order, City profile first (the Overview's
 *  order). A measure shows when at least one city has it. */
export function compareSections(
	metrics: readonly PublishedMetric[],
	summaries: readonly (CitySummary | null)[]
): CompareSection[] {
	const cities = summaries.map(
		(summary) => new Map((summary?.figures ?? []).map((f) => [f.slug, f.value]))
	);
	const sections = new Map<string, CompareSection>();
	for (const metric of metrics) {
		const grain = metric.grains.find((g) => g.grain === 'region');
		if (!grain) continue;
		const values = cities.map((city) => city.get(grain.slug) ?? null);
		const present = values.filter((value) => value !== null);
		if (!present.length) continue;
		const share = grain.unit_label.startsWith('%');
		const section = sections.get(metric.topic) ?? {
			topic: metric.topic,
			label: metric.topic_label,
			rows: []
		};
		section.rows.push({
			key: metric.key,
			label: metric.label,
			unit: grain.unit_label,
			share,
			values,
			best: share && present.length > 1 ? values.indexOf(Math.max(...present)) : null
		});
		sections.set(metric.topic, section);
	}
	return cityProfileFirst([...sections.values()]);
}

/** One CSV field, quoted when it has to be. */
export const csvCell = (text: string) =>
	/[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;

/** The comparison as CSV: topic, measure and unit, then one column per city. */
export function compareCsv(
	sections: readonly { label: string; rows: readonly CompareRow[] }[],
	cities: readonly string[]
): string {
	const lines = [['Topic', 'Measure', 'Unit', ...cities]];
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
	return lines.map((line) => line.map(csvCell).join(',')).join('\n') + '\n';
}
