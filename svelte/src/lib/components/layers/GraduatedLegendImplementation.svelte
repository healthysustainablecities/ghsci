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
	import { Blend, ChevronDown, ChevronUp, Eye, EyeOff } from '@lucide/svelte';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import { conditionDotClass } from '#lib/components/ui/status-pill/index.js';
	import {
		legendClasses,
		type ChoroplethScale,
		type ClassTally,
		type LegendClass
	} from '#lib/choropleth/index.js';
	import IndicatorAbout from '#lib/components/indicators/IndicatorAbout.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { compact, formatHeadline, WIDE_SCREEN } from '#lib/utils.js';
	import { benchmarkMark } from './benchmark.js';
	import PaletteSwatches from './PaletteSwatches.svelte';
	import { shareText } from './shareText.js';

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
		benchmark = null,
		shareBar = false,
		opacity = null,
		onOpacity,
		stale = false,
		collapsed = false
	}: {
		/** The surface's opacity, 0–1; the slider shows when this and `onOpacity` are given. */
		opacity?: number | null;
		onOpacity?: (value: number) => void;
		/** The painted values predate a settings change. */
		stale?: boolean;
		/** Start folded to the colour strip, whatever the width. */
		collapsed?: boolean;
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
		/** A value the squares are read against, marked on the folded strip and named
		 *  under the classes. */
		benchmark?: number | null;
		/** A share of 0–100 %: the title and the colour bar, without the class table. */
		shareBar?: boolean;
	} = $props();

	const rows = $derived(legendClasses(scale, classes));
	const mark = $derived(benchmark === null ? null : benchmarkMark(benchmark, scale));
	const openText = ({ open, low, high }: LegendClass) =>
		open === 'below'
			? m.distribution_under({ value: formatHeadline(high) })
			: m.distribution_from({ value: formatHeadline(low) });
	/** An end of the folded strip. */
	const endText = (row: LegendClass) =>
		row.open ? openText(row) : compact(row === rows[0] ? row.low : row.high);
	// Tailwind's `sm`, the width the analysis page stops being a phone at.
	// svelte-ignore state_referenced_locally
	let expanded = $state(!collapsed && window.matchMedia(`(${WIDE_SCREEN})`).matches);

	const iconButton =
		'text-muted-foreground hover:text-accent-foreground hover:bg-accent focus-visible:ring-ring flex size-6 shrink-0 items-center justify-center rounded-md outline-hidden focus-visible:ring-2';
</script>

<div class="space-y-1">
	<div class="flex items-start gap-0.5">
		<div class="min-w-0 flex-1 pt-0.5 text-xs font-medium break-words">
			{#if stale}
				<span
					class="mr-1 inline-block size-1.5 rounded-full align-middle {conditionDotClass(
						'attention'
					)}"
					role="img"
					aria-label={m.indicator_mark_stale()}
				></span>
			{/if}{label}
		</div>
		{#if about}
			<IndicatorAbout {label} {about} notes={stale ? [m.legend_stale_note()] : []} />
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
		{#if opacity !== null && onOpacity}
			<Popover.Root>
				<Popover.Trigger
					class={iconButton}
					aria-label={m.legend_opacity()}
					title={m.legend_opacity()}
				>
					<Blend class="size-3.5" />
				</Popover.Trigger>
				<Popover.Content side="top" align="end" class="w-56 p-3">
					<div class="mb-2 flex items-center text-xs font-medium">
						{m.legend_opacity()}
						<span class="text-muted-foreground ml-auto tabular-nums">
							{Math.round(opacity * 100)}%
						</span>
					</div>
					<Slider
						value={Math.round(opacity * 100)}
						min={10}
						onValueChange={(v) => onOpacity(v / 100)}
						ariaLabel={m.legend_opacity()}
					/>
				</Popover.Content>
			</Popover.Root>
		{/if}
		{#if !shareBar}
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
		{/if}
	</div>
	<!-- Class colours, in order — identical to the map's `step` ramp. Faded while
		 the layer is hidden, when they key nothing on screen. -->
	{#if shareBar}
		<div class={['space-y-1 transition-opacity', !visible && 'opacity-40']}>
			<div class="flex h-2 overflow-hidden rounded-sm border" aria-hidden="true">
				<PaletteSwatches colors={scale.colors} layout="flex" />
			</div>
			<div class="text-muted-foreground flex justify-between text-2xs tabular-nums">
				<span>0 %</span>
				<span>100 %</span>
			</div>
		</div>
	{:else if !expanded}
		<div class={['space-y-1 transition-opacity', !visible && 'opacity-40']} aria-hidden="true">
			{#if mark}
				<span
					class="border-t-foreground mb-0 block size-0 -translate-x-1/2 border-4 border-b-0 border-transparent"
					style:margin-left="{(mark.at / rows.length) * 100}%"
					data-testid="legend-benchmark"
				></span>
			{/if}
			<div class="flex h-2 overflow-hidden rounded-sm border">
				<PaletteSwatches colors={scale.colors} layout="flex" />
			</div>
			<div
				class="text-muted-foreground flex justify-between text-2xs tabular-nums"
				data-testid="legend-ends"
			>
				<span>{endText(rows[0])}</span>
				<span>{endText(rows[rows.length - 1])}</span>
			</div>
		</div>
	{/if}
	{#if !shareBar}
		<!-- Hidden by its wrapper: a table takes no height under its rows', so `sr-only` on it
			 left it hanging below the map, and the page scrolled by as much. -->
		<div class={[!expanded && 'sr-only']}>
			<table
				class={['w-full text-2xs tabular-nums transition-opacity', !visible && 'opacity-40']}
				aria-label={m.legend_table_label({ label })}
				aria-busy={counting}
			>
				<thead class="text-muted-foreground text-2xs">
					<tr>
						<th scope="col" class="pb-0.5 text-left font-medium">{m.legend_column_value()}</th>
						<th scope="col" class="pb-0.5 text-right font-medium">
							{countLabel ?? m.legend_column_cells()}
						</th>
						<th scope="col" class="pb-0.5 pl-2 text-right font-medium">
							{m.legend_column_people()}
						</th>
					</tr>
				</thead>
				<tbody>
					{#each rows as row, index (index)}
						{@const low = formatHeadline(row.low)}
						{@const high = formatHeadline(row.high)}
						<tr>
							<th scope="row" class="py-px text-left font-normal">
								<span class="flex items-center gap-1.5">
									<span
										class="border-border size-2.5 shrink-0 rounded-[2px] border"
										style:background-color={row.color}
										aria-hidden="true"
									></span>
									{#if row.open}
										{openText(row)}
									{:else if low === high}
										{low}
									{:else}
										<span aria-hidden="true">{low}–{high}</span>
										<span class="sr-only">{m.legend_range({ low, high })}</span>
									{/if}
								</span>
							</th>
							<td class="py-px text-right">
								{row.cells !== null ? compact(row.cells) : ''}
							</td>
							<td class="py-px pl-2 text-right">{shareText(row.share)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
	{#if mark}
		<p class="text-muted-foreground text-2xs tabular-nums">{mark.label}</p>
	{/if}
	{#if reference}
		<p class="text-muted-foreground text-2xs tabular-nums">{reference}</p>
	{/if}
</div>
