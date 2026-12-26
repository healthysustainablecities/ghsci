import { resultClassesQuery, resultSummaryQuery } from '#lib/api/results.js';
import { distributionLimits, fixedScaleFor } from '#lib/choropleth/index.js';
import type { ResultFrame } from './resultsController.svelte.js';

/** The staged and visible charts must ask for exactly the same classes and regional figure. */
export function distributionQueries(projectId: () => string, frame: () => ResultFrame | null) {
	const limits = $derived.by(() => {
		const current = frame();
		if (!current) return [];
		const { summary, item } = current;
		return distributionLimits(
			summary.values,
			fixedScaleFor(item.unit)?.domain ?? null,
			item.distribution?.target?.value ?? null
		);
	});
	const counts = resultClassesQuery(
		projectId,
		() => (limits.length ? (frame()?.summary.resultSetId ?? null) : null),
		() => limits,
		() => null
	);
	const figure = resultSummaryQuery(
		projectId,
		() => frame()?.city?.result_set_id ?? null,
		() => null
	);
	return { counts, figure, limits: () => limits };
}
