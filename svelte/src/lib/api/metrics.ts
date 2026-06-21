// Metric families — one conceptual indicator across its spatial grains, from the
// backend `/api/v1/catalog/metrics` projection (the consumption view of the rollup
// model). Drives the Results explorer's metric picker + grain selector: the user
// picks a metric once and switches grain, instead of seeing each grain as a
// separate slug. The response is unstructured on the wire (the route returns a
// cached Response), so the family shape is typed here.
import { browser } from '$app/environment';
import { createQuery } from '@tanstack/svelte-query';
import { api } from '$lib/api/client';
import { queryKeys } from '$lib/api/queryKeys';
import { unwrap } from '$lib/api/submit';

export type MetricGrainMember = { grain: string; slug: string };

export type MetricFamily = {
	key: string;
	name: string;
	category: string | null;
	/** Preferred display grain: grid_cell (choropleth) when present, else coarsest. */
	default_grain: string;
	/** Available grains, finest → coarsest. */
	grains: MetricGrainMember[];
};

type MetricsResponse = { items: MetricFamily[] };

/** The indicator catalog as metric families. Catalog data changes only on app
 *  release → cached an hour, like the enums. */
export function catalogMetricsQuery() {
	return createQuery(() => ({
		queryKey: queryKeys.catalogMetrics(),
		enabled: browser,
		staleTime: 60 * 60_000,
		queryFn: async () =>
			unwrap(await api.GET('/api/v1/catalog/metrics')) as unknown as MetricsResponse
	}));
}
