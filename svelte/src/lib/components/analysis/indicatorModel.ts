import type { IndicatorListItem } from '$lib/api/indicators';
import type { MetricFamily } from '$lib/api/metrics';

export type GrainOption = { grain: string; item: IndicatorListItem };
export type RenderableFamily = {
	key: string;
	name: string;
	category: string | null;
	default_grain: string;
	options: GrainOption[];
};

export function buildRenderableFamilies(
	metrics: readonly MetricFamily[],
	items: readonly IndicatorListItem[]
): RenderableFamily[] {
	const bySlug = new Map(items.map((item) => [item.slug, item]));
	return metrics
		.map((family) => ({
			key: family.key,
			name: family.name,
			category: family.category,
			default_grain: family.default_grain,
			options: family.grains
				.filter((grain) => grain.grain === 'grid_cell' || grain.grain === 'sample_point')
				.map((grain) => ({ grain: grain.grain, item: bySlug.get(grain.slug) }))
				.filter((option): option is GrainOption => option.item !== undefined)
		}))
		.filter((family) => family.options.length > 0);
}

export function defaultGrainOption(family: RenderableFamily): GrainOption {
	return (
		family.options.find((option) => option.grain === family.default_grain) ?? family.options[0]
	);
}

export function finiteIndicatorValues(
	values: Record<string, number | null>
): Record<string, number> {
	return Object.fromEntries(
		Object.entries(values).filter(
			(entry): entry is [string, number] =>
				typeof entry[1] === 'number' && Number.isFinite(entry[1])
		)
	);
}
