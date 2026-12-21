// The bounded value summary behind the Results choropleth's scale and legend.
// The values themselves are painted from tile attributes, so this is all the
// browser fetches per metric: at most 101 quantiles and two counts, then the
// legend's count per class once the scale is built from them.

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

/** Each class's cells and people, for the breaks one scale classed the map with. */
export type ClassCounts = {
	/** Whose people these are: two metrics can share their breaks. */
	resultSetId: string;
	/** The breaks these were counted at; counts for other breaks describe another scale. */
	breaks: number[];
	/** `breaks.length + 1` classes, low to high. */
	cells: number[];
	/** People in each class, or null when the grain has no population. */
	population: number[] | null;
};

/** Count the cells and people in each class of a scale's `breaks`, under the same
 *  display floor its summary was taken with. */
export async function fetchValueClasses(
	projectId: string,
	resultSetId: string,
	breaks: readonly number[],
	minimum: number | null,
	signal?: AbortSignal
): Promise<ClassCounts> {
	const params = new URLSearchParams({ format: 'classes' });
	for (const stop of breaks) params.append('breaks', String(stop));
	if (minimum !== null) params.set('minimum', String(minimum));
	const response = await apiFetch(
		`/api/v1/projects/${projectId}/indicator-results/${resultSetId}/values?${params}`,
		{ signal }
	);
	if (!response.ok)
		throw await apiProblemFromResponse(response, 'Could not load the legend counts.');
	const body = (await response.json()) as Record<string, unknown>;
	if (String(body.result_set_id) !== resultSetId)
		throw new Error('values classes: result-set identity mismatch');
	const answered = body.breaks;
	if (
		!Array.isArray(answered) ||
		answered.length !== breaks.length ||
		answered.some((stop, index) => Number(stop) !== breaks[index])
	)
		throw new Error('values classes: counted at other breaks');
	const counts = (raw: unknown, integer: boolean) =>
		Array.isArray(raw) &&
		raw.length === breaks.length + 1 &&
		raw.every((n) => (integer ? Number.isSafeInteger(n) : Number.isFinite(n)) && n >= 0);
	const population = body.population ?? null;
	if (!counts(body.cells, true) || (population !== null && !counts(population, false)))
		throw new Error('values classes: invalid counts');
	return {
		resultSetId,
		breaks: [...breaks],
		cells: body.cells as number[],
		population: population as number[] | null
	};
}
