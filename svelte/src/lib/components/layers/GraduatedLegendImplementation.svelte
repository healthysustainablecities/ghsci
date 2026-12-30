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
	// hides the surface while the legend stays, so it can be shown again. On a phone
	// those buttons are one "Layer" menu, and what they open is in the card.
	import { Blend, ChevronDown, ChevronUp, Eye, EyeOff } from '@lucide/svelte';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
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
		stale = false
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
	} = $props();

	const rows = $derived(legendClasses(scale, classes));
	/** A column without figures, or any on their way, is left out. */
	const counted = $derived(counting || rows.some((row) => row.cells !== null));
	const shared = $derived(counting || rows.some((row) => row.share !== null));
	const limits = $derived(legendLimits(scale, formatBar));
	const rule = $derived(legendRule(scale));
	const mark = $derived(benchmark === null ? null : benchmarkMark(benchmark, scale));
	const along = (at: number) => `${(at / rows.length) * 100}%`;
	let expanded = $state(false);
	// What the phone's menu has opened in the card.
	let aboutShown = $state(false);
	let opacityShown = $state(false);
	const adjustable = $derived(opacity !== null && !!onOpacity);
	/** Only a legend that changes its layer has the menu: the others' buttons fit. */
	const menu = $derived(!!onToggleVisible || adjustable);
	const aboutLines = $derived(
		about ? [about.detail, about.basis, stale && m.legend_stale_note()].filter(Boolean) : []
	);
	/** A map of yes and no is its two rows: always open, with no bar of limits, the
	 *  "yes" row first. */
	const answers = $derived(scale.answers);
	const open = $derived(expanded || !!answers);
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
		onclick={() => (expanded = !expanded)}
	>
		{m.legend_classes()}
		{#if expanded}<ChevronUp />{:else}<ChevronDown />{/if}
	</Button>
{/snippet}

<div class="space-y-1">
	<!-- On a touch screen the buttons take a line of their own where the title needs the room. -->
	<div class="flex items-start gap-0.5 pointer-coarse:flex-wrap pointer-coarse:items-center">
		<div class="min-w-0 flex-1 basis-30 pt-0.5 text-xs font-medium break-words">
			{#if stale}
				<StatusDot
					condition="attention"
					label={m.indicator_mark_stale()}
					class="mr-1 size-1.5 align-middle"
				/>
			{/if}{title}
		</div>
		{#if menu}
			<DropdownMenu.Root>
				<DropdownMenu.Trigger
					size="xs"
					class="phone:inline-flex phone:min-h-11 phone:min-w-11 text-muted-foreground ml-auto hidden"
				>
					{m.legend_layer_menu()}
				</DropdownMenu.Trigger>
				<DropdownMenu.Content side="top" align="end">
					{#if about}
						<DropdownMenu.Item onSelect={() => (aboutShown = !aboutShown)}>
							{aboutShown ? m.legend_about_hide() : m.legend_about_show()}
						</DropdownMenu.Item>
					{/if}
					{#if onToggleVisible}
						<DropdownMenu.Item onSelect={onToggleVisible}>
							{visible ? m.legend_hide() : m.legend_show()}
						</DropdownMenu.Item>
					{/if}
					{#if adjustable}
						<DropdownMenu.Item onSelect={() => (opacityShown = !opacityShown)}>
							{opacityShown ? m.legend_opacity_hide() : m.legend_opacity_show()}
						</DropdownMenu.Item>
					{/if}
				</DropdownMenu.Content>
			</DropdownMenu.Root>
		{/if}
		<div class={['ml-auto flex shrink-0 gap-0.5', menu && 'phone:hidden']}>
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
	{#if aboutShown && about}
		<div class="phone:block text-muted-foreground hidden text-xs" data-testid="legend-about">
			<p>{about.summary}</p>
			{#each aboutLines as line (line)}
				<p>{line}</p>
			{/each}
		</div>
	{/if}
	{#if opacityShown && opacity !== null && onOpacity}
		<div class="phone:block hidden [&_[data-slot=slider]]:h-11">
			{@render opacityControl(onOpacity, opacity)}
		</div>
	{/if}
	{#if !answers}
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
	{/if}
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
	{#if !answers}
		{@render classesToggle()}
	{/if}
	{#if open && !title.startsWith(fullName)}
		<p class="text-muted-foreground text-2xs">{fullName}</p>
	{/if}
	<!-- Hidden by its wrapper: a table takes no height under its rows', so `sr-only` on it
		 left it hanging below the map, and the page scrolled by as much. -->
	<div class={[!open && 'sr-only']}>
		<table
			class={['w-full text-2xs tabular-nums transition-opacity', !visible && 'opacity-40']}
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
									{row.low === 0
										? (answers.no ?? m.legend_binary_no())
										: (answers.yes ?? m.legend_binary_yes())}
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
</div>
