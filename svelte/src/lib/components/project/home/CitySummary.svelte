<script lang="ts">
	// The city's results, once published: one box per topic, as the Analysis
	// Indicators list groups them, and one line per figure. What a figure measures
	// is behind its ⓘ, the same one the Analysis legend opens. A share with a
	// 25-city reference carries one black mark at the 25 cities' median; its value
	// is the mark's tooltip. The bar is the city's one colour, never a grade.
	//
	// Layout by container, not viewport, so it holds wherever the page is narrow
	// or wide: the boxes flow into two balanced columns once the summary is 56rem
	// wide, and each box puts a row on one line once IT is 30rem wide (name, a
	// fixed number column, the bar), else the bar goes under the name.
	import IndicatorAbout from '#lib/components/indicators/IndicatorAbout.svelte';
	import { topicIcon } from '#lib/components/indicators/families.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatDate, formatNumber } from '#lib/utils.js';
	import type { CitySection, CityTile } from './citySummary.js';

	let {
		sections,
		computedAt = null,
		timetableHref = null,
		run = null
	}: {
		sections: CitySection[];
		computedAt?: string | null;
		/** Set when the project has no timetable feed: where to add one. */
		timetableHref?: string | null;
		/** A run in progress. `preparing`: the server cannot read the results while
		 *  data preparation rebuilds them, so the boxes hold their place. `updating`:
		 *  these are the previous results, until the run publishes new ones. */
		run?: 'preparing' | 'updating' | null;
	} = $props();

	// Shares to a tenth, always shown ("98.0%" beside "87.9%"); other figures by
	// size, small scores to a hundredth so walkability 0.79 does not read 0.8.
	const format = (value: number) =>
		formatNumber(value, {
			maximumFractionDigits: Math.abs(value) >= 100 ? 0 : Math.abs(value) >= 10 ? 1 : 2
		});
	const share = (value: number) =>
		formatNumber(value, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
	const percent = (value: number) => `${Math.min(100, Math.max(0, value))}%`;
	const shown = (tile: CityTile) => (tile.share ? `${share(tile.value)}%` : format(tile.value));
	const about = (tile: CityTile) => ({
		summary: tile.summary,
		detail: `${tile.unit} · ${tile.grainLabel}`,
		basis: tile.basis
	});
	// A name's last word carries its ⓘ, so the two never part when the name wraps.
	const allButLastWord = (label: string) => label.split(' ').slice(0, -1).join(' ');
	const lastWord = (label: string) => label.split(' ').at(-1);
	// Near either end of the bar the tooltip opens inward, so it never runs past
	// the box (or the screen, on a phone).
	const tipSide = (median: number) =>
		median > 70 ? 'right-0' : median < 30 ? 'left-0' : 'left-1/2 -translate-x-1/2';
</script>

<section
	aria-labelledby="city-summary-title"
	class="@container space-y-4"
	data-testid="city-summary"
>
	<div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
		<h2 id="city-summary-title" class="text-base font-semibold">{m.city_summary_title()}</h2>
		<div class="text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
			{#if sections.some((section) => section.tiles.some((tile) => tile.reference))}
				<span class="flex items-center gap-1.5">
					<span class="bg-foreground h-3 w-0.5 rounded-full" aria-hidden="true"></span>
					{m.city_summary_median()}
				</span>
			{/if}
			{#if computedAt && run !== 'preparing'}
				<span>{m.city_summary_computed({ date: formatDate(computedAt) })}</span>
			{/if}
			{#if run}
				<span class={cn('flex items-center gap-1.5 font-medium', conditionTextClass('busy'))}>
					<span class={cn('size-2 rounded-full', conditionDotClass('busy'))} aria-hidden="true"
					></span>
					{run === 'preparing' ? m.city_summary_preparing() : m.city_summary_updating()}
				</span>
			{/if}
		</div>
	</div>

	{#if run === 'preparing' && !sections.length}
		<p class="bg-card text-muted-foreground rounded-xl border px-3 py-2.5 text-sm">
			{m.city_summary_comes_back()}
		</p>
		<!-- Placeholder boxes in the real boxes' frame, so the page keeps its shape
			 until the results return. -->
		<div class="columns-1 gap-4 @4xl:columns-2" aria-hidden="true">
			{#each [4, 2, 3, 2] as rows, index (index)}
				<div class="bg-card mb-4 break-inside-avoid rounded-2xl border px-5 pt-4 pb-2 shadow-sm">
					<Skeleton class="h-4 w-44" />
					<div class="mt-1">
						{#each { length: rows }, row (row)}
							<div
								class="grid min-h-11 grid-cols-[minmax(0,1fr)_4.5rem_35%] items-center gap-x-4 border-t first:border-t-0"
							>
								<Skeleton class="h-3 w-3/4" />
								<Skeleton class="h-3 w-11 justify-self-end" />
								<Skeleton class="h-2 rounded-full" />
							</div>
						{/each}
					</div>
				</div>
			{/each}
		</div>
	{/if}

	<!-- Columns, not a grid: boxes of different heights stack without the gaps a
		 row-aligned grid leaves beside a short one. -->
	<div class="columns-1 gap-4 @4xl:columns-2">
		{#each sections as section (section.topic)}
			{@const Icon = topicIcon(section.topic)}
			<section
				aria-label={section.label}
				class="bg-card text-card-foreground @container mb-4 break-inside-avoid rounded-2xl border px-5 pt-4 pb-2 shadow-sm"
			>
				<h3 class="flex items-center gap-2 text-sm font-semibold">
					<Icon class="text-muted-foreground size-4" aria-hidden="true" />
					{section.label}
				</h3>
				<ul aria-label={section.label} class="mt-1">
					{#each section.tiles as tile (tile.key)}
						<li
							class="grid min-h-11 grid-cols-[minmax(0,1fr)_auto] items-center gap-x-4 gap-y-1.5 border-t py-2 first:border-t-0 @min-[30rem]:grid-cols-[minmax(0,1fr)_4.5rem_35%] @min-[30rem]:py-1.5"
						>
							<!-- ⓘ inline at the end of the name, held to its last word, so a
								 long name wraps with it rather than leaving it alone below. -->
							<span class="min-w-0 text-sm">
								{allButLastWord(tile.label)}
								<span class="whitespace-nowrap">
									{lastWord(tile.label)}<IndicatorAbout
										label={tile.label}
										about={about(tile)}
										class="-my-1 ml-0.5 inline-flex align-middle"
									/>
								</span>
							</span>
							<span class="justify-self-end text-sm font-semibold whitespace-nowrap tabular-nums">
								{shown(tile)}
							</span>
							{#if tile.share}
								{@const reference = tile.reference}
								<div class="relative col-span-2 h-4 @min-[30rem]:col-span-1">
									<div
										class="bg-muted absolute inset-x-0 top-1 h-2 rounded-full"
										role="img"
										aria-label={reference
											? m.city_summary_bar({
													value: share(tile.value),
													median: share(reference.p50)
												})
											: `${share(tile.value)}%`}
									>
										<div
											class="absolute inset-y-0 left-0 rounded-full bg-sky-500"
											style:width={percent(tile.value)}
										></div>
									</div>
									{#if reference}
										{@const median = m.city_summary_median_value({ median: share(reference.p50) })}
										<!-- A button so the value is reachable by keyboard too; 20 px wide
											 around a 2 px mark so a pointer can find it. -->
										<button
											type="button"
											aria-label={median}
											class="group/tick focus-visible:ring-ring absolute -top-1 h-6 w-5 -translate-x-1/2 cursor-default rounded-sm outline-none focus-visible:ring-2"
											style:left={percent(reference.p50)}
										>
											<span
												class="bg-foreground absolute top-0.5 left-1/2 h-5 w-0.5 -translate-x-1/2 rounded-full"
												aria-hidden="true"
											></span>
											<span
												aria-hidden="true"
												data-testid="median-tip"
												class={cn(
													'bg-primary text-primary-foreground pointer-events-none absolute bottom-full z-10 mb-1.5 hidden rounded-md px-2 py-1 text-xs whitespace-nowrap shadow-md group-hover/tick:block group-focus-visible/tick:block',
													tipSide(reference.p50)
												)}
											>
												{median}
											</span>
										</button>
									{/if}
								</div>
							{:else}
								<span class="text-muted-foreground col-span-2 text-xs @min-[30rem]:col-span-1">
									{tile.unit}
								</span>
							{/if}
						</li>
					{/each}
				</ul>
				{#if section.topic === 'public_transport' && timetableHref}
					<p class="text-muted-foreground border-t py-2.5 text-xs">
						{m.city_summary_timetable_needed()}
						<a
							href={timetableHref}
							class="font-medium text-sky-700 hover:underline dark:text-sky-400"
						>
							{m.city_summary_timetable_add()}
						</a>
					</p>
				{/if}
			</section>
		{/each}
	</div>
</section>
