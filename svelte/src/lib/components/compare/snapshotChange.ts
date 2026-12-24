// Two snapshots of a city compared: one row per measure of the published catalog, for
// the whole city or for one of its areas.
import type { PublishedMetric } from '#lib/api/metrics.js';
import type { components } from '#lib/api/schema.js';
import { cityProfileFirst } from '#lib/components/indicators/families.js';
import { csvCell } from './compare.js';

export type ChangeFigure = components['schemas']['ChangeFigure'];
export type ChangeRow = { key: string; label: string; unit: string; figure: ChangeFigure };
export type ChangeSection = { topic: string; label: string; rows: ChangeRow[] };

/** The areas compared, by name. */
export const areaNames = (figures: readonly ChangeFigure[]) =>
	[...new Set(figures.map((f) => f.area))].filter((area) => area !== null).sort();

/** The rows of `area` (null: the whole city), grouped by topic in catalog order. */
export function changeSections(
	metrics: readonly PublishedMetric[],
	figures: readonly ChangeFigure[],
	area: string | null
): ChangeSection[] {
	const bySlug = new Map(figures.filter((f) => f.area === area).map((f) => [f.slug, f]));
	const sections = new Map<string, ChangeSection>();
	for (const metric of metrics) {
		const grain = metric.grains.find((g) => g.grain === (area === null ? 'region' : 'custom_area'));
		const figure = grain && bySlug.get(grain.slug);
		if (!figure) continue;
		const section = sections.get(metric.topic) ?? {
			topic: metric.topic,
			label: metric.topic_label,
			rows: []
		};
		section.rows.push({ key: metric.key, label: metric.label, unit: grain.unit_label, figure });
		sections.set(metric.topic, section);
	}
	return cityProfileFirst([...sections.values()]);
}

const COLUMNS = [
	'older_published',
	'older',
	'newer',
	'newer_published',
	'revision',
	'change',
	'within_revision',
	'broken'
] as const;

/** Every figure compared, the whole city's and each area's, as CSV. */
export function changeCsv(
	metrics: readonly PublishedMetric[],
	figures: readonly ChangeFigure[]
): string {
	const lines = [['area', 'topic', 'measure', 'unit', 'indicator', ...COLUMNS]];
	for (const area of [null, ...areaNames(figures)]) {
		for (const section of changeSections(metrics, figures, area)) {
			for (const { label, unit, figure } of section.rows) {
				lines.push([
					area ?? '',
					section.label,
					label,
					unit,
					figure.slug,
					...COLUMNS.map((column) => String(figure[column] ?? ''))
				]);
			}
		}
	}
	return lines.map((line) => line.map(csvCell).join(',')).join('\n') + '\n';
}
