<script lang="ts">
	// The city's whole-city figures, once results are published. A topic whose
	// shares carry the 25-city reference (the access shares) reads as a ranking:
	// each share against the middle half of the 25 cities and their median, and the
	// quartile it reaches. Standouts restate those placements as sentences, and
	// every other topic is a compact card of figures. The project card above holds
	// the actions (compare, share, report).
	import { topicIcon } from '#lib/components/indicators/families.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn, formatDate, formatNumber } from '#lib/utils.js';
	import { RANK_LABELS, RANKS, type CitySection, type CityTile, type Rank } from './citySummary.js';

	let {
		sections,
		computedAt = null
	}: {
		sections: CitySection[];
		computedAt?: string | null;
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
	// A ranking reads best ranked shares first (in catalog order), then the shares
	// with no reference, then the scores that are not shares at all.
	const order = (tile: CityTile) => (tile.rank ? 0 : tile.share ? 1 : 2);
	const ranking = (section: CitySection) => [...section.tiles].sort((a, b) => order(a) - order(b));

	// Blue for at or above the median, orange below it; each quartile also differs
	// in lightness, so the two sides never rest on hue alone.
	const BAR: Record<Rank, string> = {
		top: 'bg-blue-700 dark:bg-blue-400',
		above: 'bg-blue-400 dark:bg-blue-300',
		below: 'bg-orange-300 dark:bg-orange-300',
		bottom: 'bg-orange-600 dark:bg-orange-500'
	};
	const PILL: Record<Rank, string> = {
		top: 'bg-blue-100 text-blue-900 dark:bg-blue-950 dark:text-blue-200',
		above: 'bg-blue-50 text-blue-700 dark:bg-blue-950/50 dark:text-blue-300',
		below: 'bg-orange-50 text-orange-800 dark:bg-orange-950/50 dark:text-orange-200',
		bottom: 'bg-orange-100 text-orange-900 dark:bg-orange-950 dark:text-orange-100'
	};

	const ranked = $derived(sections.filter((section) => section.tiles.some((tile) => tile.rank)));
	const others = $derived(sections.filter((section) => !ranked.includes(section)));
	const standouts = $derived(
		ranked
			.flatMap((section) => section.tiles)
			.filter((tile) => tile.rank && tile.reference)
			.sort((a, b) => RANKS.indexOf(a.rank!) - RANKS.indexOf(b.rank!))
	);

	function standoutText(tile: CityTile): string {
		const reference = tile.reference!;
		const value = share(tile.value);
		const median = share(reference.p50);
		return tile.rank === 'top'
			? m.city_summary_standout_top({ value, median, top: share(reference.p75) })
			: m.city_summary_standout({ value, median });
	}
</script>

<section aria-labelledby="city-summary-title" class="space-y-4" data-testid="city-summary">
	<div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
		<h2 id="city-summary-title" class="text-base font-semibold">{m.city_summary_title()}</h2>
		{#if computedAt}
			<p class="text-muted-foreground text-xs">
				{m.city_summary_computed({ date: formatDate(computedAt) })}
			</p>
		{/if}
	</div>

	<div class="flex flex-wrap items-start gap-4">
		{#each ranked as section, index (section.topic)}
			<!-- `rankings` is where the project card's summary jumps to: the first table. -->
			<section
				id={index === 0 ? 'rankings' : undefined}
				aria-label={section.label}
				class="bg-card text-card-foreground min-w-0 flex-[2_1_40rem] rounded-2xl border p-5 shadow-sm"
			>
				<div class="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-2">
					<div>
						<h3 class="text-sm font-semibold">{section.label}</h3>
						<p class="text-muted-foreground text-xs">{m.city_summary_against()}</p>
					</div>
					<div class="text-muted-foreground flex flex-wrap gap-x-4 gap-y-1 text-xs">
						<span class="flex items-center gap-1.5">
							<span class="bg-muted-foreground/20 h-2 w-3.5" aria-hidden="true"></span>
							{m.city_summary_middle_half()}
						</span>
						<span class="flex items-center gap-1.5">
							<span class="bg-foreground h-3 w-0.5" aria-hidden="true"></span>
							{m.city_summary_median()}
						</span>
					</div>
				</div>
				<!-- No sideways scroll on a phone: a row stacks there, the label and value
					 over the bar and the placing. -->
				<div class="mt-3">
					<ul aria-label={section.label}>
						{#each ranking(section) as tile (tile.key)}
							<li
								class="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1.5 border-t py-2 first:border-t-0 sm:grid-cols-[minmax(9rem,1.3fr)_4rem_minmax(0,2fr)_7rem]"
							>
								<span class="text-sm">{tile.label}</span>
								<span class="text-right text-sm font-semibold tabular-nums">{shown(tile)}</span>
								{#if tile.share}
									{@const reference = tile.reference}
									<div
										class="bg-muted relative h-2.5 rounded-full"
										role="img"
										aria-label={reference
											? m.city_summary_bar({
													value: share(tile.value),
													median: share(reference.p50)
												})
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
											class={cn(
												'absolute inset-y-0.5 left-0 rounded-full',
												tile.rank ? BAR[tile.rank] : 'bg-muted-foreground/40'
											)}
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
									<span class="text-muted-foreground text-xs">{tile.unit}</span>
								{/if}
								{#if tile.rank}
									<span
										class={cn(
											'justify-self-start rounded-full px-2 py-0.5 text-xs font-semibold whitespace-nowrap',
											PILL[tile.rank]
										)}
									>
										{RANK_LABELS[tile.rank]}
									</span>
								{:else if tile.share}
									<span class="text-muted-foreground text-xs">{m.city_summary_no_reference()}</span>
								{:else}
									<span></span>
								{/if}
							</li>
						{/each}
					</ul>
				</div>
			</section>
		{/each}

		{#if standouts.length}
			<section
				aria-labelledby="standouts-title"
				class="bg-card text-card-foreground min-w-0 flex-[1_1_20rem] rounded-2xl border p-5 shadow-sm"
			>
				<h3 id="standouts-title" class="text-sm font-semibold">{m.city_summary_standouts()}</h3>
				<p class="text-muted-foreground text-xs">{m.city_summary_standouts_note()}</p>
				<ul class="mt-2">
					{#each standouts as tile (tile.key)}
						<li class="flex items-center gap-3 border-t py-2.5 first:border-t-0">
							<span
								class={cn(
									'w-24 shrink-0 rounded-lg px-1.5 py-1 text-center text-[11px] leading-tight font-semibold',
									PILL[tile.rank!]
								)}
							>
								{RANK_LABELS[tile.rank!]}
							</span>
							<span class="min-w-0">
								<span class="block text-sm font-medium">{tile.label}</span>
								<span class="text-muted-foreground block text-xs tabular-nums">
									{standoutText(tile)}
								</span>
							</span>
						</li>
					{/each}
				</ul>
			</section>
		{/if}

		{#each others as section (section.topic)}
			{@const Icon = topicIcon(section.topic)}
			<section
				aria-label={section.label}
				class="bg-card text-card-foreground min-w-0 flex-[1_1_18rem] rounded-2xl border p-5 shadow-sm"
			>
				<h3 class="flex items-center gap-2 text-sm font-semibold">
					<Icon class="text-muted-foreground size-4" aria-hidden="true" />
					{section.label}
				</h3>
				<ul class="mt-2" aria-label={section.label}>
					{#each section.tiles as tile (tile.key)}
						<li class="border-t py-2 first:border-t-0">
							<div class="flex items-baseline justify-between gap-3">
								<span class="text-sm">{tile.label}</span>
								<span class="shrink-0 text-right">
									<span class="text-sm font-semibold tabular-nums">{shown(tile)}</span>
									{#if !tile.share}
										<span class="text-muted-foreground text-xs">{tile.unit}</span>
									{/if}
								</span>
							</div>
							<p class="text-muted-foreground line-clamp-2 text-xs">{tile.summary}</p>
							{#if tile.share}
								<div class="bg-muted mt-1.5 h-1.5 overflow-hidden rounded-full" aria-hidden="true">
									<div
										class="h-full rounded-full bg-sky-500"
										style:width={percent(tile.value)}
									></div>
								</div>
							{/if}
						</li>
					{/each}
				</ul>
			</section>
		{/each}
	</div>
</section>
