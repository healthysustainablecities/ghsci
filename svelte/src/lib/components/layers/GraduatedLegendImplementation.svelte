<script lang="ts">
	// The legend of a map in colour classes: a short title with the unit, one bar of the
	// classes' colours with its limits under it, and on demand the table of the classes.
	// It renders the SAME `ChoroplethScale` the map paints, so it always matches the
	// drawn colours.
	//
	// The classes are a table, so a screen reader reads them as one, open or closed: a
	// row per class, low to high, with its range and its shares of the squares and of
	// the residents. The counts come from the server for exactly these breaks; until
	// they do, the ranges stand alone.
	//
	// It is also where the painted layer is explained and switched off, as in Felt
	// and ArcGIS Online: ⓘ opens what the indicator measures on demand, and the eye
	// hides the surface while the legend stays, so it can be shown again.
	//
	// On a phone only the colour key shows, and one button opens all the rest under it:
	// in the sheet over the map (`sheet`), or from one line under the map (`row`).
	import { Blend, ChevronDown, ChevronUp, Eye, EyeOff } from '@lucide/svelte';
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import { Switch } from '#lib/components/ui/switch/index.js';
	import { StatusDot } from '#lib/components/ui/status-pill/index.js';
	import {
		legendClasses,
		legendLimits,
		legendRule,
		type ChoroplethScale,
		type ClassTally
	} from '#lib/choropleth/index.js';
	import { HelpHint } from '#lib/components/ui/help-hint/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, compact, formatHeadline, formatNumber } from '#lib/utils.js';
	import type { Snippet } from 'svelte';
	import { benchmarkMark } from './benchmark.js';
	import PaletteSwatches from './PaletteSwatches.svelte';
	import { shareText, wholePercent } from './shareText.js';

	let {
		scale,
		title,
		fullName,
		format = formatHeadline,
		formatUnit = format,
		formatBar = format,
		notes = [],
		gridNote = null,
		classes = null,
		counting = false,
		about = null,
		visible = true,
		onToggleVisible,
		countLabel = null,
		reference = null,
		benchmark = null,
		opacity = null,
		onOpacity,
		stale = false,
		layout = 'card',
		expanded = $bindable(false),
		onExpanded,
		lead
	}: {
		scale: ChoroplethScale;
		/** Short, with the unit. */
		title: string;
		/** What the title leaves out; shown with the classes. */
		fullName: string;
		/** A limit. */
		format?: (value: number) => string;
		/** A limit with its unit, where a class is named: "0–0.25 km". */
		formatUnit?: (value: number) => string;
		/** A limit under the bar, where a long number has no room. */
		formatBar?: (value: number) => string;
		/** What the colours leave unsaid; shown with the classes. */
		notes?: string[];
		/** The grid the values were measured on, where it is not the map's; always shown. */
		gridNote?: string | null;
		/** Each class's cells and people; null until counted, or if they cannot be. */
		classes?: ClassTally | null;
		/** The counts are on their way: the table is busy until they land. */
		counting?: boolean;
		/** What the layer measures, its unit and grain, and how it was formed. */
		about?: { summary: string; detail?: string; basis?: string } | null;
		visible?: boolean;
		onToggleVisible?: () => void;
		/** What is counted instead of map squares; it is then counted, not shared out. */
		countLabel?: string | null;
		/** A figure to read the classes against, such as the whole city's. */
		reference?: string | null;
		/** A value the squares are read against, marked on the bar and named under it. */
		benchmark?: number | null;
		/** The surface's opacity, 0–1; the slider shows when this and `onOpacity` are given. */
		opacity?: number | null;
		onOpacity?: (value: number) => void;
		/** The painted values predate a settings change. */
		stale?: boolean;
		/** `sheet` and `row`: a phone's, see above. */
		layout?: 'card' | 'sheet' | 'row';
		/** The classes, and on a phone all the details, are open. */
		expanded?: boolean;
		onExpanded?: (expanded: boolean) => void;
		/** What a phone's details open with. */
		lead?: Snippet;
	} = $props();

	const uid = $props.id();

	const rows = $derived(legendClasses(scale, classes));
	/** A column without figures, or any on their way, is left out. */
	const counted = $derived(counting || rows.some((row) => row.cells !== null));
	const shared = $derived(counting || rows.some((row) => row.share !== null));
	const limits = $derived(legendLimits(scale, formatBar));
	const rule = $derived(legendRule(scale));
	const mark = $derived(benchmark === null ? null : benchmarkMark(benchmark, scale));
	const along = (at: number) => `${(at / rows.length) * 100}%`;
	function toggle() {
		expanded = !expanded;
		onExpanded?.(expanded);
	}
	const aboutLines = $derived(
		about ? [about.detail, about.basis, stale && m.legend_stale_note()].filter(Boolean) : []
	);
	/** A map of yes and no is its two rows: always open, with no bar of limits, the
	 *  "yes" row first. On a phone its key is the two colours with their words. */
	const answers = $derived(scale.answers);
	const open = $derived(expanded || (!!answers && layout === 'card'));
	const answerOf = (row: (typeof rows)[number]) =>
		row.low === 0 ? (answers?.no ?? m.legend_binary_no()) : (answers?.yes ?? m.legend_binary_yes());
	const listed = $derived(answers ? rows.toReversed() : rows);
</script>

{#snippet opacityControl(set: (value: number) => void, value: number)}
	<div class="mb-2 flex items-center text-xs font-medium">
		{m.legend_opacity()}
		<span class="text-muted-foreground ml-auto tabular-nums">{wholePercent(value)}</span>
	</div>
	<Slider
		value={Math.round(value * 100)}
		min={10}
		onValueChange={(v) => set(v / 100)}
		ariaLabel={m.legend_opacity()}
	/>
{/snippet}

{#snippet classesToggle()}
	<!-- Pulled left by its padding, so the word lines up with the title and the bar. -->
	<Button
		variant="ghost"
		size="xs"
		class="touch-area pointer-coarse:after:-inset-y-2.5 -ml-2"
		aria-expanded={expanded}
		onclick={toggle}
	>
		{m.legend_classes()}
		{#if expanded}<ChevronUp />{:else}<ChevronDown />{/if}
	</Button>
{/snippet}

{#snippet name()}
	{#if stale}
		<StatusDot
			condition="attention"
			label={m.indicator_mark_stale()}
			class="mr-1 size-1.5 align-middle"
		/>
	{/if}{title}
{/snippet}

{#snippet key()}
	<!-- Class colours, in order — identical to the map's `step` ramp. Faded while
		 the layer is hidden, when they key nothing on screen. Outlined, as the palest
		 class hardly shows on a light card. -->
	<div class={['relative pt-1 transition-opacity', !visible && 'opacity-40']} aria-hidden="true">
		{#if mark}
			<span
				class="border-t-foreground absolute -top-0.5 size-0 -translate-x-1/2 border-4 border-b-0 border-transparent"
				style:left={along(mark.at)}
				data-testid="legend-benchmark"
			></span>
		{/if}
		<div class="outline-muted-foreground flex h-2.5 outline" data-testid="legend-bar">
			<PaletteSwatches colors={scale.colors} />
		</div>
		<span class="bg-muted-foreground absolute top-0 left-0 h-4.5 w-px" data-legend-end></span>
		<span class="bg-muted-foreground absolute top-0 right-0 h-4.5 w-px" data-legend-end></span>
		<div class="text-muted-foreground relative h-5 text-2xs tabular-nums">
			{#if !scale.whole}
				{#each scale.breaks as _, index (index)}
					<span
						class="bg-muted-foreground absolute top-0 h-1 w-px -translate-x-1/2"
						style:left={along(index + 1)}
					></span>
				{/each}
			{/if}
			{#each limits as { at, text } (at)}
				<span
					class={[
						'absolute top-1 whitespace-nowrap',
						at === rows.length ? '-translate-x-full' : at > 0 && '-translate-x-1/2'
					]}
					style:left={along(at)}
					data-legend-limit
				>
					{text}
				</span>
			{/each}
		</div>
	</div>
{/snippet}

<!-- What the bar is read against, and how its classes were cut. -->
{#snippet reading()}
	{#if mark}
		<p class="text-muted-foreground text-2xs tabular-nums">{mark.label}</p>
	{/if}
	{#if reference}
		<p class="text-muted-foreground text-2xs tabular-nums">{reference}</p>
	{/if}
	{#if rule}
		<p class="text-muted-foreground text-2xs">
			{rule.method === 'equal'
				? m.legend_rule_equal_steps({
						step: formatNumber(rule.step, { maximumSignificantDigits: 3 })
					})
				: m.legend_rule_equal_counts()}
		</p>
	{/if}
	{#if gridNote}
		<p class="text-muted-foreground text-2xs">{gridNote}</p>
	{/if}
{/snippet}

{#snippet table()}
	<!-- A row cuts a long title short: it is whole here. -->
	{#if open && (layout === 'row' || !title.startsWith(fullName))}
		<p class="text-muted-foreground text-2xs">{title.startsWith(fullName) ? title : fullName}</p>
	{/if}
	<!-- Hidden by its wrapper: a table takes no height under its rows', so `sr-only` on it
		 left it hanging below the map, and the page scrolled by as much. -->
	<div class={[!open && 'sr-only']}>
		<table
			class={[
				'w-full tabular-nums transition-opacity',
				layout === 'card' ? 'text-2xs' : 'text-xs [&_td]:py-1 [&_tbody_th]:py-1',
				!visible && 'opacity-40'
			]}
			aria-label={m.legend_table_label({ label: fullName })}
			aria-busy={counting}
		>
			<thead class="text-muted-foreground text-2xs">
				<tr>
					<th scope="col" class="pb-0.5 text-left font-medium">
						{answers ? m.legend_column_area() : m.legend_column_value()}
					</th>
					{#if counted}
						<th scope="col" class="pb-0.5 text-right font-medium">
							{countLabel ?? m.legend_column_cells()}
						</th>
					{/if}
					{#if shared}
						<th scope="col" class="pb-0.5 pl-2 text-right font-medium">
							{m.legend_column_people()}
						</th>
					{/if}
				</tr>
			</thead>
			<tbody>
				{#each listed as row, index (index)}
					{const high = $derived(formatUnit(row.high))}
					<tr>
						<th scope="row" class="py-px text-left font-normal whitespace-nowrap">
							<span class="flex items-center gap-1.5">
								<span
									class="border-muted-foreground size-2.5 shrink-0 rounded-[2px] border"
									style:background-color={row.color}
									aria-hidden="true"
								></span>
								{#if answers}
									{answerOf(row)}
								{:else if row.open === 'below'}
									<span aria-hidden="true">&lt;{high}</span>
									<span class="sr-only">{m.distribution_under({ value: high })}</span>
								{:else if row.open}
									{const value = $derived(formatUnit(row.low))}
									<span aria-hidden="true">&gt;{value}</span>
									<span class="sr-only">{m.distribution_from({ value })}</span>
								{:else if formatUnit(row.low) === high}
									{high}
								{:else}
									{const low = $derived(format(row.low))}
									<span aria-hidden="true">{low}–{high}</span>
									<span class="sr-only">{m.legend_range({ low, high })}</span>
								{/if}
							</span>
						</th>
						{#if counted}
							<td class="py-px text-right">
								{#if !countLabel}
									{shareText(row.squares)}
								{:else if row.cells !== null}
									{compact(row.cells)}
								{/if}
							</td>
						{/if}
						{#if shared}
							<td class="py-px pl-2 text-right">{shareText(row.share)}</td>
						{/if}
					</tr>
				{/each}
			</tbody>
		</table>
	</div>
	{#if open}
		{#each notes as note (note)}
			<p class="text-muted-foreground text-2xs">{note}</p>
		{/each}
	{/if}
{/snippet}

<!-- The colours with their first and last limit (a map of yes and no: its two words). -->
{#snippet line()}
	{const ends = $derived(
		answers ? rows.map(answerOf) : [limits[0], limits[limits.length - 1]].map(({ text }) => text)
	)}
	<span
		class="text-muted-foreground flex min-w-28 flex-1 items-center gap-2 text-2xs whitespace-nowrap tabular-nums"
		aria-hidden="true"
	>
		{ends[0]}
		<span
			class="outline-muted-foreground flex h-2 min-w-0 flex-1 outline"
			data-testid="legend-line"
		>
			<PaletteSwatches colors={scale.colors} />
		</span>
		{ends[ends.length - 1]}
	</span>
{/snippet}

{#snippet details()}
	{#if expanded}
		{@render lead?.()}
		{@render reading()}
	{/if}
	{@render table()}
	{#if expanded}
		{#if about}
			<div class="text-muted-foreground mt-2 space-y-1 text-xs" data-testid="legend-about">
				<p>{about.summary}</p>
				{#each aboutLines as line (line)}
					<p>{line}</p>
				{/each}
			</div>
		{/if}
		{#if opacity !== null && onOpacity}
			<div class="mt-3 border-t pt-3 [&_[data-slider-thumb]]:size-7 [&_[data-slot=slider]]:h-11">
				{@render opacityControl(onOpacity, opacity)}
			</div>
		{/if}
		{#if onToggleVisible}
			<label class="flex min-h-11 items-center justify-between border-t text-xs font-medium">
				<span id="{uid}-visible">{m.legend_on_map()}</span>
				<!-- Drawn small: a touch reaches 44 px around it. -->
				<Switch
					checked={visible}
					onCheckedChange={onToggleVisible}
					aria-labelledby="{uid}-visible"
					class="relative after:absolute after:-inset-3.5"
				/>
			</label>
		{/if}
	{/if}
{/snippet}

{#if layout === 'row'}
	<button
		type="button"
		class="focus-visible:ring-ring flex h-11 w-full items-center gap-2.5 rounded text-left outline-hidden focus-visible:ring-2 focus-visible:ring-inset"
		aria-expanded={expanded}
		onclick={toggle}
	>
		<!-- Open, the full bar is under the row: the colours are not shown twice. -->
		{const barBelow = $derived(expanded && !answers)}
		<span class={['text-muted-foreground min-w-0 truncate text-xs', barBelow && 'flex-1']}>
			{@render name()}
		</span>
		{#if !barBelow}{@render line()}{/if}
		<ChevronDown
			class={['text-muted-foreground size-4 shrink-0', expanded && 'rotate-180']}
			aria-hidden="true"
		/>
	</button>
	<div class={['space-y-1', expanded && 'pb-3']}>
		{#if expanded && !answers}{@render key()}{/if}
		{@render details()}
	</div>
{:else if layout === 'sheet'}
	{#if answers}
		<!-- As high as a bar with its limits: the sheet keeps its height. -->
		<div class="flex h-8.5 items-center gap-4 text-xs" aria-hidden="true">
			{#each listed as row (row.low)}
				<span class="flex min-w-0 items-center gap-1.5">
					<span
						class="border-muted-foreground size-3 shrink-0 rounded-[2px] border"
						style:background-color={row.color}
					></span>
					<span class="truncate">{answerOf(row)}</span>
				</span>
			{/each}
		</div>
	{:else}
		{@render key()}
	{/if}
	<div class="flex h-11 items-center justify-between gap-2">
		<span class="text-muted-foreground line-clamp-2 min-w-0 text-xs">{@render name()}</span>
		<Button
			variant="ghost"
			size="sm"
			class="-mr-2 min-h-11 aria-expanded:bg-transparent"
			aria-expanded={expanded}
			onclick={toggle}
		>
			{expanded ? m.legend_details_close() : m.legend_details()}
			{#if expanded}<ChevronDown />{:else}<ChevronUp />{/if}
		</Button>
	</div>
	<div class="space-y-1">{@render details()}</div>
{:else}
	<div class="space-y-1">
		<!-- On a touch screen the buttons take a line of their own where the title needs the room. -->
		<div class="flex items-start gap-0.5 pointer-coarse:flex-wrap pointer-coarse:items-center">
			<div class="min-w-0 flex-1 basis-30 pt-0.5 text-xs font-medium break-words">
				{@render name()}
			</div>
			<div class="ml-auto flex shrink-0 gap-0.5">
				{#if about}
					<HelpHint
						label={m.legend_about({ label: fullName })}
						title={fullName}
						content={about.summary}
					>
						{#each aboutLines as line (line)}
							<p class="text-muted-foreground text-xs">{line}</p>
						{/each}
					</HelpHint>
				{/if}
				{#if onToggleVisible}
					<Button
						variant="ghost"
						size="icon-xs"
						class="text-muted-foreground"
						aria-pressed={!visible}
						aria-label={visible ? m.legend_hide() : m.legend_show()}
						title={visible ? m.legend_hide() : m.legend_show()}
						data-testid="indicator-visibility"
						onclick={onToggleVisible}
					>
						{#if visible}<Eye class="size-3.5" />{:else}<EyeOff class="size-3.5" />{/if}
					</Button>
				{/if}
				{#if opacity !== null && onOpacity}
					<Popover.Root>
						<Popover.Trigger
							class={cn(
								buttonVariants({ variant: 'ghost', size: 'icon-xs' }),
								'text-muted-foreground'
							)}
							aria-label={m.legend_opacity()}
							title={m.legend_opacity()}
						>
							<Blend class="size-3.5" />
						</Popover.Trigger>
						<Popover.Content side="top" align="end" class="w-56 p-3">
							{@render opacityControl(onOpacity, opacity)}
						</Popover.Content>
					</Popover.Root>
				{/if}
			</div>
		</div>
		{#if !answers}{@render key()}{/if}
		{@render reading()}
		{#if !answers}
			{@render classesToggle()}
		{/if}
		{@render table()}
	</div>
{/if}
