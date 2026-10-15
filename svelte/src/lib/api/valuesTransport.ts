// The bounded value summary behind the Results choropleth's scale and legend.
// The values themselves are painted from tile attributes, so this is all the
// browser fetches per metric: at most 101 quantiles and two counts.

import { apiFetch } from './client';
import { apiProblemFromResponse } from './submit';

/** Fixed-size distribution used when the tile already carries feature values. */
export type ValueSummary = {
	resultSetId: string;
	indicatorSlug: string;
	grain: string;
	/** Features in reporting scope, including missing/non-finite values. */
	count: number;
	/** Exact finite population represented by the percentile sample. */
	finiteCount: number;
	/** R-7 quantiles from 0% through 100%; at most 101 values. */
	values: Float64Array;
};

/** Fetch the bounded distribution for a value already present in map tiles. */
export async function fetchValueSummary(
	projectId: string,
	resultSetId: string,
	minimum: number | null,
	signal?: AbortSignal
): Promise<ValueSummary> {
	const params = new URLSearchParams({ format: 'summary' });
	if (minimum !== null) params.set('minimum', String(minimum));
	const response = await apiFetch(
		`/api/v1/projects/${projectId}/indicator-results/${resultSetId}/values?${params}`,
		{ signal }
	);
	if (!response.ok)
		throw await apiProblemFromResponse(response, 'Could not load the indicator distribution.');
	const body = (await response.json()) as Record<string, unknown>;
	if (String(body.result_set_id) !== resultSetId)
		throw new Error('values summary: result-set identity mismatch');
	const raw = body.percentiles;
	if (!Array.isArray(raw) || raw.length > 101 || raw.some((value) => !Number.isFinite(value)))
		throw new Error('values summary: invalid percentile sample');
	const count = Number(body.count);
	const finiteCount = Number(body.finite_count);
	if (
		!Number.isSafeInteger(count) ||
		!Number.isSafeInteger(finiteCount) ||
		count < 0 ||
		finiteCount < 0 ||
		finiteCount > count ||
		(finiteCount === 0 ? raw.length !== 0 : raw.length !== 101)
	)
		throw new Error('values summary: invalid counts');
	for (let index = 1; index < raw.length; index += 1) {
		if (Number(raw[index]) < Number(raw[index - 1]))
			throw new Error('values summary: percentile sample is not monotonic');
	}
	return {
		resultSetId: String(body.result_set_id),
		indicatorSlug: String(body.indicator_slug),
		grain: String(body.grain),
		count,
		finiteCount,
		values: Float64Array.from(raw as number[])
	};
}
