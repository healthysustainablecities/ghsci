<script lang="ts">
	// The city at a glance, on a card over its map: the topics, the figures of the one
	// chosen, and what the figure on the map says. Figures are the stored whole-city
	// results. Everything keeps its place from one figure to the next.
	import { ArrowRight, Map as MapIcon } from '@lucide/svelte';
	import type { AddressLookupResponse } from '#lib/api/addressLookup.js';
	import type { WorkspaceReports } from '#lib/api/workspace.js';
	import { exactDistance } from '#lib/choropleth/index.js';
	import { BAND, CHOSEN } from '#lib/components/indicators/listStyles.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import HelpHint from '#lib/components/ui/help-hint/HelpHint.svelte';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';
	import CityReportMenu from './CityReportMenu.svelte';
	import { minutes } from './profile.js';
	import type { Measure, TopicView } from './topics.js';

	let {
		name,
		facts,
		topics,
		selected = $bindable(),
		walks = null,
		pending = false,
		reports = null,
		analysisHref,
		nextAction = true,
		onpick,
		about
	}: {
		name: string;
		facts: string[];
		topics: TopicView[];
		/** The slug of the measure on the map. */
		selected: string | null;
		/** The walks from the address looked up. */
		walks?: AddressLookupResponse['rows'] | null;
		/** The figures exist and are not read yet: their places are held. */
		pending?: boolean;
		reports?: WorkspaceReports | null;
		analysisHref: string;
		/** Analysis is the page's one next action, unless a banner carries another. */
		nextAction?: boolean;
		/** A figure was chosen from the list: not a topic, which only changes the list. */
		onpick?: () => void;
		/** What opens the page's notes. */
		about?: Snippet;
	} = $props();

	const topic = $derived(
		topics.find(({ measures }) => measures.some(({ slug }) => slug === selected))
	);
	const measure = $derived(topic?.measures.find(({ slug }) => slug === selected));
	const rows = $derived(topic?.measures ?? []);
	/** Analysis, opened on what the map shows: a metric, or the input layer it draws. */
	const exploreHref = $derived.by(() => {
		if (!measure) return analysisHref;
		const { source } = measure.map;
		if ('layer' in source) return `${analysisHref}?layer=${encodeURIComponent(source.layer)}`;
		return `${analysisHref}?metric=${encodeURIComponent(measure.metric)}`;
	});
	const shares = $derived(rows.some(({ residents }) => residents !== null));
	const only = $derived(rows.every(({ text, residents }) => !text || residents !== null));

	/** The walk from the address to what `of` measures; none for any other figure. */
	function walkOf(of: Measure): string | null {
		const { source } = of.map;
		if (!walks || !('access' in source)) return null;
		const row = walks.find(({ key }) => key === source.access);
		if (!row) return null;
		return row.distance_m == null
			? m.address_beyond({ distance: exactDistance(row.horizon_m) })
			: minutes(row.distance_m);
	}
	const walked = $derived(rows.some((row) => walkOf(row) !== null));

	const ACCENT = 'text-sky-800 dark:text-sky-300';
</script>

<section
	aria-labelledby="city-profile-title"
	class="bg-card text-card-foreground flex min-w-0 flex-col px-4 pb-3 max-md:flex-1 md:absolute md:top-3.5 md:right-3.5 md:z-10 md:h-[min(37rem,calc(100%-1.75rem))] md:w-86 md:overflow-y-auto md:rounded-xl md:border md:pt-4 md:shadow-lg lg:w-102 lg:px-5"
>
	<h1
		id="city-profile-title"
		class="text-xl leading-tight font-semibold tracking-[-0.015em] text-balance max-md:sr-only"
	>
		{name || m.project_unnamed()}
	</h1>

	{#if pending}
		<div aria-hidden="true">
			<Skeleton class="mt-3 h-4 w-3/5" />
			<Skeleton class="mt-4 h-10" />
			<Skeleton class="mt-4 h-14" />
			{#each { length: 6 }, index (index)}
				<Skeleton class="mt-4 h-6" />
			{/each}
		</div>
	{:else}
		{#if facts.length}
			<p class="text-muted-foreground mt-1 text-xs max-md:hidden">{facts.join(' · ')}</p>
		{/if}
		{#if topics.length}
			<div
				role="group"
				aria-label={m.topics_label()}
				class="-mx-4 flex flex-wrap border-b md:mt-2 lg:-mx-5 [@media(max-height:760px)]:md:mt-0"
			>
				{#each topics as one (one.id)}
					<button
						type="button"
						aria-pressed={one === topic}
						class={cn(
							'text-muted-foreground hover:text-foreground focus-visible:ring-ring -mb-px flex min-h-12 flex-auto flex-col items-center gap-1 border-b-2 border-transparent px-1 pt-2 pb-1.5 text-[0.6875rem] whitespace-nowrap outline-hidden focus-visible:ring-2 focus-visible:ring-inset lg:text-xs',
							one === topic && cn('border-current', ACCENT)
						)}
						onclick={() => {
							if (one !== topic)
								selected = (one.measures.find(({ text }) => text) ?? one.measures[0]).slug;
						}}
					>
						<one.icon class="size-4.5" aria-hidden="true" />
						{one.title}
					</button>
				{/each}
			</div>
		{/if}
		{#if measure}
			<div class="flex min-h-16 items-start gap-2 py-2.5" data-testid="statement">
				<p class="flex-1 text-sm leading-snug lg:text-[0.9375rem]" aria-live="polite">
					{#if measure.text}
						<span class={cn('text-xl leading-none font-semibold tracking-[-0.02em]', ACCENT)}>
							{measure.text}
						</span>
					{/if}
					{measure.statement}
				</p>
				<HelpHint title={measure.name} content={measure.note} class="-mr-1.5 pointer-coarse:-my-2">
					{@render about?.()}
				</HelpHint>
			</div>
			<div
				class="text-muted-foreground flex justify-between gap-3 border-b pb-1 text-xs"
				aria-hidden="true"
			>
				<span class="flex-1">{m.measure_choose()}</span>
				{#if walked}<span>{m.address_your_walk()}</span>{/if}
				<!-- Named only where every figure is one. -->
				<span class="min-w-15 text-right">{shares && only ? m.measure_residents() : ''}</span>
			</div>
			<!-- Made anew for each topic, so that each starts at its top. -->
			{#key topic?.id}
				<div role="group" aria-label={topic?.title} class="rows -mx-4 lg:-mx-5">
					{#each rows as row, index (row.slug)}
						{const chosen = $derived(row === measure)}
						{const walk = $derived(walkOf(row))}
						{#if row.heading && row.heading !== rows[index - 1]?.heading}
							<h2 class={cn('heading', BAND, 'px-4 lg:px-5')}>
								{row.heading}
							</h2>
						{/if}
						<button
							type="button"
							aria-pressed={chosen}
							class={cn(
								'row hover:bg-accent focus-visible:ring-ring w-full px-4 text-left text-sm outline-hidden focus-visible:ring-2 focus-visible:ring-inset lg:px-5',
								chosen && CHOSEN
							)}
							onclick={() => {
								selected = row.slug;
								onpick?.();
							}}
						>
							<row.icon
								class={cn('size-4.5', chosen ? ACCENT : 'text-muted-foreground')}
								aria-hidden="true"
							/>
							<!-- Over the columns this row leaves empty. -->
							<span
								class={cn(
									'leading-tight',
									row.text === null ? 'col-span-3' : row.residents === null && 'col-span-2'
								)}
							>
								{row.name}
							</span>
							{#if row.residents !== null}
								<span class="justify-self-end">
									{#if walk}
										<span class="sr-only">{m.address_your_walk()}</span>
										<span class={cn('text-xs font-medium whitespace-nowrap tabular-nums', ACCENT)}>
											{walk}
										</span>
									{:else if !walked}
										<span
											class={['dots', chosen && 'chosen']}
											style:--share="{row.residents}%"
											aria-hidden="true"
										></span>
									{/if}
								</span>
							{/if}
							{#if row.text !== null}
								<span class="text-right text-base font-semibold whitespace-nowrap tabular-nums">
									{row.text}
								</span>
							{/if}
						</button>
					{/each}
				</div>
			{/key}
		{:else}
			<p class="py-2 text-xs">{@render about?.()}</p>
		{/if}
	{/if}

	<div class="mt-auto flex flex-wrap items-center gap-2 border-t pt-3">
		<Button
			href={exploreHref}
			class="flex-auto px-2.5"
			size="sm"
			data-role={nextAction ? 'next-action' : undefined}
		>
			<MapIcon class="md:max-lg:hidden" aria-hidden="true" />
			{m.overview_explore()}
			<ArrowRight class="ml-auto max-[23.75rem]:hidden md:max-lg:hidden" aria-hidden="true" />
		</Button>
		{#if !pending && reports?.items?.length}
			<CityReportMenu {reports} short />
		{/if}
	</div>
</section>

<style>
	.rows {
		--row: 2.625rem;
	}

	.row {
		display: grid;
		grid-template-columns: 1.25rem minmax(0, 1fr) auto 3.75rem;
		gap: 0.75rem;
		align-items: center;
		min-height: var(--row);
		padding-block: 0.25rem;
	}

	/* Over the map the card has one size and its list alone scrolls, under the heading of
	   what is in view; its foot fades for as long as there is more. */
	@media (min-width: 48rem) {
		.rows {
			flex: 1 1 0;
			min-height: calc(2 * var(--row));
			overflow-y: auto;
			overscroll-behavior: contain;
			scrollbar-width: thin;
			padding-bottom: 1.25rem;
			scroll-padding: 1.875rem 0 1.25rem;
			mask: linear-gradient(to top, transparent, #000 1.5rem);
		}

		.heading {
			position: sticky;
			top: 0;
			z-index: 1;
		}
	}

	/* Ten dots, filled for as many residents of ten: the last one in part. */
	.dots {
		display: block;
		width: 5.3125rem;
		height: 0.53125rem;
		background: linear-gradient(
			to right,
			color-mix(in oklab, var(--muted-foreground) 75%, transparent) var(--share),
			color-mix(in oklab, var(--muted-foreground) 22%, transparent) var(--share)
		);
		mask: radial-gradient(circle closest-side, #000 82%, transparent 90%) 0 0 / 10% 100%;
	}

	.dots.chosen {
		background: linear-gradient(
			to right,
			var(--color-sky-700) var(--share),
			color-mix(in oklab, var(--muted-foreground) 22%, transparent) var(--share)
		);
	}

	:global(.dark) .dots.chosen {
		background: linear-gradient(
			to right,
			var(--color-sky-400) var(--share),
			color-mix(in oklab, var(--muted-foreground) 22%, transparent) var(--share)
		);
	}

	@media (max-width: 47.99rem) {
		.dots {
			width: 4.375rem;
			height: 0.4375rem;
		}
	}

	/* No room for them beside the names. */
	@media (max-width: 23.74rem), (min-width: 48rem) and (max-width: 63.99rem) {
		.dots {
			display: none;
		}
	}

	@media (min-width: 48rem) and (max-height: 760px) {
		.rows {
			--row: 2.1875rem;
		}
	}
</style>
