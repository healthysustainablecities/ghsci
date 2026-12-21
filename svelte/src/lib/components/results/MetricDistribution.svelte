<script lang="ts">
	// How the city's residents are spread over the values of the painted metric, in
	// the bar at the top of the map. Which metrics have one, and the target if any,
	// is the server's to say (`item.distribution`); this names none.
	//
	// The headline is the city's published figure, so it reads as on the Overview and
	// in the report. The bars count the people of whole squares, as the legend does.
	import MapControlBar from '#lib/components/map/MapControlBar.svelte';
	import { citySummaryQuery } from '#lib/api/citySummary.js';
	import { resultClassesQuery } from '#lib/api/results.js';
	import type { ValueSummary } from '#lib/api/valuesTransport.js';
	import type { WorkspaceIndicatorDescriptor } from '#lib/api/workspace.js';
	import {
		distributionBars,
		distributionLimits,
		fixedScaleFor,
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
		cityVersion,
		class: className = ''
	}: {
		projectId: string;
		item: WorkspaceIndicatorDescriptor;
		summary: ValueSummary;
		/** The scale the map paints `item` with. */
		scale: ChoroplethScale;
		label: string;
		unit: string;
		/** The published city results; null while a run replaces them. */
		cityVersion: string | null;
		class?: string;
	} = $props();

	const target = $derived(item.distribution?.target ?? null);
	const limits = $derived(
		distributionLimits(
			summary.values,
			fixedScaleFor(item.unit)?.domain ?? null,
			target?.value ?? null
		)
	);
	const counts = resultClassesQuery(
		() => projectId,
		() => (limits.length ? summary.resultSetId : null),
		() => limits,
		() => null
	);
	const city = citySummaryQuery(
		() => projectId,
		() => cityVersion
	);

	const exact = (value: number) => formatNumber(value, { maximumFractionDigits: 2 });
	const figure = (slug: string | undefined) =>
		city.data?.figures.find((entry) => entry.slug === slug)?.value;

	interface Shown {
		bars: DistributionBar[];
		target: number | null;
		label: string;
		readout: string;
		sentence: string;
	}
	/** This metric's chart: undefined while it is read, null when it has none. */
	const current = $derived.by<Shown | null | undefined>(() => {
		if (!limits.length || counts.isError || city.isError) return null;
		if (!counts.data || !city.data) return undefined;
		const bars = distributionBars(limits, counts.data, scale);
		if (!bars) return null;
		const chart = {
			bars,
			target: target?.value ?? null,
			label: m.distribution_label({ label })
		};
		// The share is missing when the project does not compute it.
		const met = figure(target?.share_slug);
		if (target && met !== undefined) {
			const share = `${formatHeadline(met, '%')} %`;
			return {
				...chart,
				readout: m.distribution_readout_target({ share }),
				sentence: m.distribution_explain_target({ share, target: exact(target.value), unit })
			};
		}
		const mean = figure(item.distribution?.city_slug);
		if (mean === undefined) return null;
		const value = formatHeadline(mean, unit);
		return {
			...chart,
			readout: m.distribution_readout_average({ value }),
			sentence: m.distribution_explain_average({ value, unit })
		};
	});

	// While the next metric is read the last one stays, whole and dimmed, so the
	// chart, its headline and its target are always of the same metric.
	let shown = $state.raw<Shown | null>(null);
	$effect.pre(() => {
		if (current !== undefined) shown = current;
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
