<script lang="ts">
	// The city's results, once published: one box per topic, as the Analysis
	// Indicators list groups them, and one line per figure. What a figure measures
	// is behind its ⓘ, the same one the Analysis legend opens. A share with a
	// 25-city reference shows the median beside it and a bar against the middle
	// half of the 25 cities; the bar is the city's one colour, never a grade.
	import IndicatorAbout from '#lib/components/indicators/IndicatorAbout.svelte';
	import { topicIcon } from '#lib/components/indicators/families.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatDate, formatNumber } from '#lib/utils.js';
	import type { CitySection, CityTile } from './citySummary.js';

	let {
		sections,
		cityName = '',
		computedAt = null,
		timetableHref = null
	}: {
		sections: CitySection[];
		/** Heads the value column beside the 25-city median. */
		cityName?: string;
		computedAt?: string | null;
		/** Set when the project has no timetable feed: where to add one. */
		timetableHref?: string | null;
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
	const referenced = (section: CitySection) => section.tiles.some((tile) => tile.reference);
</script>

{#snippet name(tile: CityTile)}
	<span class="flex min-w-0 items-center gap-0.5">
		<span class="text-sm">{tile.label}</span>
		<IndicatorAbout label={tile.label} about={about(tile)} />
	</span>
{/snippet}

<section aria-labelledby="city-summary-title" class="space-y-4" data-testid="city-summary">
	<div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
		<h2 id="city-summary-title" class="text-base font-semibold">{m.city_summary_title()}</h2>
		<div class="text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
			<!-- The 25 cities' marks, named once for every box. -->
			{#if sections.some(referenced)}
				<span class="flex items-center gap-1.5">
					<span class="bg-foreground h-3 w-0.5" aria-hidden="true"></span>
					{m.city_summary_median()}
				</span>
				<span class="flex items-center gap-1.5">
					<span class="bg-muted-foreground/20 h-2 w-3.5" aria-hidden="true"></span>
					{m.city_summary_middle_half()}
				</span>
			{/if}
			{#if computedAt}
				<span>{m.city_summary_computed({ date: formatDate(computedAt) })}</span>
			{/if}
		</div>
	</div>

	<div class="flex flex-wrap items-start gap-4">
		{#each sections as section (section.topic)}
			{@const Icon = topicIcon(section.topic)}
			{@const withReference = referenced(section)}
			<section
				aria-label={section.label}
				class={cn(
					'bg-card text-card-foreground min-w-0 rounded-2xl border p-5 shadow-sm',
					!withReference
						? 'flex-[1_1_22rem]'
						: section.tiles.length > 2
							? 'flex-[2_1_40rem]'
							: 'flex-[1_1_28rem]'
				)}
			>
				<h3 class="flex items-center gap-2 text-sm font-semibold">
					<Icon class="text-muted-foreground size-4" aria-hidden="true" />
					{section.label}
				</h3>
				{#if withReference}
					<div
						class="text-muted-foreground mt-3 hidden gap-x-3 pb-1 text-xs whitespace-nowrap sm:grid sm:grid-cols-[minmax(11rem,1.5fr)_4rem_6rem_minmax(0,1.6fr)]"
						aria-hidden="true"
					>
						<span></span>
						<span class="truncate text-right">{cityName}</span>
						<span class="text-right">{m.city_summary_median()}</span>
						<span></span>
					</div>
				{/if}
				<!-- No sideways scroll on a phone: a row stacks there, the name and value
					 over the bar. -->
				<ul aria-label={section.label} class={withReference ? '' : 'mt-2'}>
					{#each section.tiles as tile (tile.key)}
						<li
							class={cn(
								'grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1.5 border-t py-2 first:border-t-0',
								withReference
									? 'sm:grid-cols-[minmax(11rem,1.5fr)_4rem_6rem_minmax(0,1.6fr)]'
									: 'sm:grid-cols-[minmax(9rem,1.5fr)_auto_minmax(0,1fr)]'
							)}
						>
							{@render name(tile)}
							<span class="text-right text-sm font-semibold whitespace-nowrap tabular-nums">
								{shown(tile)}
								{#if !tile.share}
									<span class="text-muted-foreground text-xs font-normal">{tile.unit}</span>
								{/if}
							</span>
							{#if withReference}
								<span class="text-muted-foreground hidden text-right text-sm tabular-nums sm:block">
									{tile.reference ? `${share(tile.reference.p50)}%` : ''}
								</span>
							{/if}
							{#if tile.share}
								{@const reference = tile.reference}
								<div
									class="bg-muted relative col-span-2 h-2.5 rounded-full sm:col-span-1"
									role="img"
									aria-label={reference
										? m.city_summary_bar({ value: share(tile.value), median: share(reference.p50) })
										: `${share(tile.value)}%`}
								>
									{#if reference}
										<div
											class="bg-muted-foreground/20 absolute inset-y-0"
											style:left={percent(reference.p25)}
											style:width={percent(reference.p75 - reference.p25)}
										></div>
									{/if}
									<div
										class="absolute inset-y-0.5 left-0 rounded-full bg-sky-500"
										style:width={percent(tile.value)}
									></div>
									{#if reference}
										<div
											class="bg-foreground absolute -inset-y-1 w-0.5 -translate-x-1/2 rounded-full"
											style:left={percent(reference.p50)}
										></div>
									{/if}
								</div>
							{:else}
								<span class="hidden sm:block"></span>
							{/if}
						</li>
					{/each}
				</ul>
				{#if section.topic === 'public_transport' && timetableHref}
					<p class="text-muted-foreground mt-1 border-t pt-2 text-xs">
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
