<script lang="ts">
	// How the city's residents are spread over the values of the painted metric, in
	// the bar at the top of the map. Which metrics have one, and the target if any,
	// is the server's to say (`item.distribution`); this names none.
	//
	// The headline is the city's published figure, so it reads as on the Overview and
	// in the report. The bars count the people of whole squares, as the legend does.
	import { headlinePercent } from '#lib/components/layers/shareText.js';
	import MapControlBar from '#lib/components/map/MapControlBar.svelte';

	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { distributionQueries } from '#lib/analysis/distribution.svelte.js';
	import type { ValueSummary } from '#lib/api/valuesTransport.js';
	import type { WorkspaceIndicatorDescriptor } from '#lib/api/workspace.js';
	import {
		distributionBars,
		type ChoroplethScale,
		type DistributionBar
	} from '#lib/choropleth/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatHeadline, formatNumber } from '#lib/utils.js';
	import DistributionChart from './DistributionChart.svelte';

	let {
		projectId,
		item,
		summary,
		scale,
		label,
		unit,
		city,
		class: className = ''
	}: {
		projectId: string;
		item: WorkspaceIndicatorDescriptor;
		summary: ValueSummary;
		/** The scale the map paints `item` with. */
		scale: ChoroplethScale;
		label: string;
		unit: string;
		/** The regional figure published with this grid. */
		city: WorkspaceIndicatorDescriptor | null;
		class?: string;
	} = $props();

	const target = $derived(item.distribution?.target ?? null);
	const { counts, figure, limits } = distributionQueries(
		() => projectId,
		() => ({ item, summary, city })
	);
	const countsFailure = lastFailure(counts);
	const cityFailure = lastFailure(figure);

	const exact = (value: number) => formatNumber(value, { maximumFractionDigits: 2 });

	interface Shown {
		bars: DistributionBar[];
		target: number | null;
		label: string;
		readout: string;
		sentence: string;
	}
	/** This metric's chart: undefined while it is read, null when it has none. */
	const current = $derived.by<Shown | null | undefined>(() => {
		// Both read every time, before any return: a query announces only the fields
		// read so far, so one skipped while the other loads would never be seen.
		const [tally, regional] = [counts.data, figure.data];
		if (
			!limits().length ||
			!city?.result_set_id ||
			(!tally && countsFailure.current) ||
			(!regional && cityFailure.current)
		)
			return null;
		if (tally?.resultSetId !== summary.resultSetId || regional?.resultSetId !== city.result_set_id)
			return undefined;
		if (
			regional.indicatorSlug !== city.slug ||
			regional.grain !== 'region' ||
			regional.finiteCount !== 1
		)
			return null;
		const valueOfCity = regional.values[0];
		const bars = distributionBars(limits(), tally, scale);
		if (!bars) return bars;
		const chart = {
			bars,
			target: target?.value ?? null,
			label: m.distribution_label({ label })
		};
		if (target && city.slug === target.share_slug) {
			const share = headlinePercent(valueOfCity);
			return {
				...chart,
				readout: share,
				sentence: m.distribution_explain_target({ share, target: exact(target.value), unit })
			};
		}
		if (city.slug !== item.distribution?.city_slug) return null;
		const value = formatHeadline(valueOfCity, unit);
		return {
			...chart,
			readout: m.distribution_readout_average({ value }),
			sentence: m.distribution_explain_average({ value, unit })
		};
	});

	// While the next metric is read the last one stays, whole and dimmed, so the
	// chart, its headline and its target are always of the same metric.
	let last: Shown | null = null;
	let previousSlug: string | undefined;
	const shown = $derived.by(() => {
		if (current !== undefined) {
			last = current;
			previousSlug = item.slug;
		} else if (item.slug === previousSlug) return null;
		return last;
	});
</script>

{#snippet details()}
	{#if shown}
		<p>{shown.sentence}</p>
		<div class="my-2">
			<DistributionChart
				bars={shown.bars}
				target={shown.target}
				format={exact}
				label={shown.label}
				size="full"
			/>
		</div>
		<p class="text-muted-foreground text-xs">{m.distribution_note()}</p>
	{/if}
{/snippet}

<!-- Nothing on the map until the first chart is in: a metric that turns out to have
	 none would otherwise flash an empty bar. -->
{#if shown && current !== null}
	<MapControlBar
		slotName="metric-distribution"
		readout={shown.readout}
		reading={current === undefined}
		{details}
		detailsClass="w-96 max-w-[calc(100vw-2rem)]"
		class={className}
	>
		<div class={['min-w-12 flex-1 transition-opacity', current === undefined && 'opacity-50']}>
			<DistributionChart
				bars={shown.bars}
				target={shown.target}
				format={exact}
				label={shown.label}
				size="small"
			/>
		</div>
	</MapControlBar>
{/if}
