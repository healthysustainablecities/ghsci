<script lang="ts">
	// A graduated colour legend driven by an EXPLICIT scale + label, so any caller
	// (today the Analysis page's results map) renders the same classes.
	// It renders the SAME `ChoroplethScale` the map paints, so the legend always
	// matches the drawn colours.
	//
	// The legend is a table, so a screen reader reads it as one: a row per class,
	// low to high, with its range, its cells and its share of the people. The
	// counts come from the server for exactly these breaks (`format=classes`);
	// until they do, the ranges stand alone. Its rows would cover a phone's map, so
	// there they start folded into the colour strip; folded, the table is still
	// there for a screen reader.
	//
	// It is also where the painted layer is explained and switched off, as in Felt
	// and ArcGIS Online: ⓘ opens what the indicator measures on demand, and the eye
	// hides the surface while the legend stays, so it can be shown again.
	import { ChevronDown, ChevronUp, Eye, EyeOff } from '@lucide/svelte';
	import { legendClasses, type ChoroplethScale, type ClassTally } from '#lib/choropleth/index.js';
	import IndicatorAbout from '#lib/components/indicators/IndicatorAbout.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { compact, formatHeadline, formatNumber } from '#lib/utils.js';
	import PaletteSwatches from './PaletteSwatches.svelte';

	let {
		scale,
		classes = null,
		counting = false,
		label = '',
		about = null,
		visible = true,
		onToggleVisible,
		countLabel = null,
		reference = null,
		threshold = null
	}: {
		scale: ChoroplethScale;
		/** Each class's cells and people; null until counted, or if they cannot be. */
		classes?: ClassTally | null;
		/** The counts are on their way: the table is busy until they land. */
		counting?: boolean;
		label?: string;
		/** What the layer measures, its unit and grain, and how it was formed. */
		about?: { summary: string; detail: string; basis: string } | null;
		visible?: boolean;
		onToggleVisible?: () => void;
		/** What the count column counts; map squares unless said. */
		countLabel?: string | null;
		/** A figure to read the classes against, such as the whole city's. */
		reference?: string | null;
		/** Metres of a threshold paint: the map shows two colour runs, so the legend lists those two. */
		threshold?: number | null;
	} = $props();

	// Two colours at T are what the map paints (`thresholdStops`): the two end colours.
	const stripColors = $derived(
		threshold == null ? scale.colors : [scale.colors[0], scale.colors.at(-1)!]
	);
	const rows = $derived(
		threshold == null
			? legendClasses(scale, classes)
			: stripColors.map((color, i) => ({
					color,
					text: (i === 0 ? m.legend_threshold_within : m.legend_threshold_beyond)({
						distance: formatNumber(threshold)
					})
				}))
	);
	// Tailwind's `sm`, the width the analysis page stops being a phone at.
	let expanded = $state(window.matchMedia('(min-width: 40rem)').matches);

	const iconButton =
		'text-muted-foreground hover:text-accent-foreground hover:bg-accent focus-visible:ring-ring flex size-6 shrink-0 items-center justify-center rounded-md outline-hidden focus-visible:ring-2';

	const percent = (share: number) =>
		formatNumber(share, { style: 'percent', maximumFractionDigits: 0 });
	// A share rounding to 0% or 100% that is neither says so, rather than hide a
	// class's few people or claim it has them all.
	function shareText(share: number | null): string {
		if (share === null) return '';
		if (share > 0 && share < 0.005) return m.legend_share_under({ share: percent(0.01) });
		if (share < 1 && share >= 0.995) return m.legend_share_over({ share: percent(0.99) });
		return percent(share);
	}
</script>

<div class="space-y-1">
	<div class="flex items-start gap-0.5">
		<div class="text-muted-foreground min-w-0 flex-1 pt-1 text-2xs font-medium">{label}</div>
		{#if about}
			<IndicatorAbout {label} {about} />
		{/if}
		{#if onToggleVisible}
			<button
				type="button"
				aria-pressed={!visible}
				aria-label={visible ? m.legend_hide() : m.legend_show()}
				title={visible ? m.legend_hide() : m.legend_show()}
				data-testid="indicator-visibility"
				onclick={onToggleVisible}
				class={iconButton}
			>
				{#if visible}<Eye class="size-3.5" />{:else}<EyeOff class="size-3.5" />{/if}
			</button>
		{/if}
		<button
			type="button"
			aria-expanded={expanded}
			aria-label={expanded ? m.legend_classes_hide() : m.legend_classes_show()}
			title={expanded ? m.legend_classes_hide() : m.legend_classes_show()}
			onclick={() => (expanded = !expanded)}
			class={iconButton}
		>
			{#if expanded}<ChevronDown class="size-3.5" />{:else}<ChevronUp class="size-3.5" />{/if}
		</button>
	</div>
	<!-- Class colours, in order — identical to the map's `step` ramp. Faded while
		 the layer is hidden, when they key nothing on screen. -->
	{#if !expanded}
		<div class={['space-y-1 transition-opacity', !visible && 'opacity-40']} aria-hidden="true">
			<div class="flex h-2 overflow-hidden rounded-sm border">
				<PaletteSwatches colors={stripColors} layout="flex" />
			</div>
			<div class="text-muted-foreground flex justify-between text-2xs tabular-nums">
				<span>{compact(scale.min)}</span>
				<span>{compact(scale.max)}</span>
			</div>
		</div>
	{/if}
	{#if scale.reversed}
		<div class="text-muted-foreground text-2xs">{m.legend_reversed()}</div>
		<div class="text-muted-foreground text-2xs">
			{m.legend_unreached({ distance: formatNumber(scale.max) })}
		</div>
	{/if}
	<table
		class={[
			'w-full text-2xs tabular-nums transition-opacity',
			!visible && 'opacity-40',
			!expanded && 'sr-only'
		]}
		aria-label={m.legend_table_label({ label })}
		aria-busy={counting}
	>
		<thead class="text-muted-foreground text-2xs">
			<tr>
				<th scope="col" class="pb-0.5 text-left font-medium">{m.legend_column_value()}</th>
				<th scope="col" class="pb-0.5 text-right font-medium">
					{countLabel ?? m.legend_column_cells()}
				</th>
				<th scope="col" class="pb-0.5 pl-2 text-right font-medium">{m.legend_column_people()}</th>
			</tr>
		</thead>
		<tbody>
			{#each rows as row, index (index)}
				{@const low = 'low' in row ? formatHeadline(row.low) : ''}
				{@const high = 'high' in row ? formatHeadline(row.high) : ''}
				<tr>
					<th scope="row" class="py-px text-left font-normal">
						<span class="flex items-center gap-1.5">
							<span
								class="border-border size-2.5 shrink-0 rounded-[2px] border"
								style:background-color={row.color}
								aria-hidden="true"
							></span>
							{#if 'text' in row}
								{row.text}
							{:else if low === high}
								{low}
							{:else}
								<span aria-hidden="true">{low}–{high}</span>
								<span class="sr-only">{m.legend_range({ low, high })}</span>
							{/if}
						</span>
					</th>
					<td class="py-px text-right">
						{'cells' in row && row.cells !== null ? compact(row.cells) : ''}
					</td>
					<td class="py-px pl-2 text-right">{'share' in row ? shareText(row.share) : ''}</td>
				</tr>
			{/each}
		</tbody>
	</table>
	{#if reference}
		<p class="text-muted-foreground text-2xs tabular-nums">{reference}</p>
	{/if}
</div>
