// Two snapshots of a city compared: one row per measure of the published catalog, for
// the whole city or for one of its areas.
import type { PublishedMetric } from '#lib/api/metrics.js';
import type { components } from '#lib/api/schema.js';
import { byTopic, csvText, rowName, type RowName, type TopicSection } from './compare.js';

export type ChangeFigure = components['schemas']['ChangeFigure'];
export type ChangeRow = RowName & { unit: string; figure: ChangeFigure };

/** The areas compared, by name. */
export const areaNames = (figures: readonly ChangeFigure[]) =>
	[...new Set(figures.map((f) => f.area))].filter((area) => area !== null).sort();

/** The rows of `area` (null: the whole city), grouped by topic in catalog order. */
export function changeSections(
	metrics: readonly PublishedMetric[],
	figures: readonly ChangeFigure[],
	area: string | null
): TopicSection<ChangeRow>[] {
	const bySlug = new Map(figures.filter((f) => f.area === area).map((f) => [f.slug, f]));
	const wanted = area === null ? 'region' : 'custom_area';
	return byTopic(metrics, (metric) => {
		const grain = metric.grains.find((g) => g.grain === wanted);
		const figure = grain && bySlug.get(grain.slug);
		return figure ? { ...rowName(metric), unit: grain.unit_label, figure } : null;
	});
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
	return csvText(lines);
}
