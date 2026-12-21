<script lang="ts" module>
	/** A grid result's raster for the figures on screen, and where it stands: not read
	 *  yet, kept by a run, or known (its address, or null for none). */
	export type GridRaster = { url: string | null; state: 'pending' | 'busy' | 'ready' };
</script>

<script lang="ts">
	// One topic of the city profile: its figures, how they are measured, and a map. The
	// map, and the request for it, wait until the reader is near.
	import { ArrowRight } from '@lucide/svelte';
	import type { Geometry } from 'geojson';
	import { accessViewQuery, walkingMap } from '#lib/api/access.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import { MediaQuery } from 'svelte/reactivity';
	import ClassLegend from './ClassLegend.svelte';
	import ProfileMap from './ProfileMap.svelte';
	import type { TopicView } from './topics.js';

	let {
		projectId,
		name,
		topic,
		version,
		region,
		regionPending = false,
		unsettled = false,
		gridRaster = { url: null, state: 'pending' },
		analysisHref
	}: {
		projectId: string;
		name: string;
		topic: TopicView;
		/** The generation of the figures, which the map is asked for. */
		version: string | null;
		region: Geometry | null;
		regionPending?: boolean;
		/** A run may be keeping the results from readers. */
		unsettled?: boolean;
		/** For a map of a grid result. */
		gridRaster?: GridRaster;
		analysisHref: string;
	} = $props();

	// Wide: the map spans the page under the card, which keeps the study area clear of it.
	const wide = new MediaQuery('min-width: 64rem', true);
	/** The card's width and margins, in pixels. */
	const CARD_PX = 24 + 400 + 24;

	let near = $state(false);
	function whenNear(node: HTMLElement) {
		const observer = new IntersectionObserver(
			(entries) => {
				if (!entries.some((entry) => entry.isIntersecting)) return;
				near = true;
				observer.disconnect();
			},
			// The app scrolls its `main`; a margin counts only on the root itself.
			{ root: node.closest('main'), rootMargin: '300px 0px' }
		);
		observer.observe(node);
		return () => observer.disconnect();
	}

	const source = $derived(topic.map?.source);
	const accessKey = $derived(source && 'access' in source ? source.access : null);
	const view = accessViewQuery(
		() => projectId,
		() => accessKey,
		() => (near ? version : null)
	);
	const raster = $derived(
		accessKey
			? walkingMap(projectId, view, unsettled)
			: { ...gridRaster, none: null, horizon: null }
	);
	const headingId = $derived(`profile-topic-${topic.id}`);
</script>

<!-- Wide, with a map: the map across the page and the figures on a card over it, as
	 in the hero. Without one, or on a phone, the card's content in the page's flow. -->
<section
	aria-labelledby={headingId}
	data-testid="profile-topic"
	class={cn('profile-topic relative border-b', !topic.map && 'px-5 py-10 lg:px-14 lg:py-11')}
>
	<div class={cn('profile-card min-w-0', topic.map && 'px-5 py-10 lg:px-14 lg:py-11')}>
		<h2 id={headingId} class="text-xl font-semibold tracking-[-0.01em] text-balance">
			{topic.title}
		</h2>
		<p class="text-muted-foreground mt-2 max-w-lg text-sm">{topic.intro}</p>
		<dl class={cn('mt-4 border-t', topic.map && 'max-w-lg')}>
			{#each topic.figures as { slug, label, text } (slug)}
				<div class="flex flex-row-reverse items-baseline justify-end gap-3.5 border-b py-2">
					<dt class="min-w-0 flex-1 text-sm font-medium">{label}</dt>
					<dd class="w-22 shrink-0 text-xl font-semibold tracking-[-0.01em] tabular-nums">
						{text}
					</dd>
				</div>
			{/each}
		</dl>
		<a
			href={topic.metric
				? `${analysisHref}?metric=${encodeURIComponent(topic.metric)}`
				: analysisHref}
			class="mt-4 inline-flex items-center gap-1 text-sm text-sky-700 hover:underline dark:text-sky-400"
		>
			{m.topic_explore()}
			<ArrowRight class="size-3.5" aria-hidden="true" />
		</a>
		{#if topic.definition.length}
			<details class="mt-3 max-w-lg text-sm">
				<summary class="w-fit cursor-pointer text-sky-700 hover:underline dark:text-sky-400">
					{m.topic_how_measured()}
				</summary>
				<ul class="text-muted-foreground mt-2 list-disc space-y-1 pl-5">
					{#each topic.definition as paragraph (paragraph)}
						<li>{paragraph}</li>
					{/each}
				</ul>
			</details>
		{/if}
	</div>

	{#if topic.map}
		{@const { title, subtitle, alt, breaks, ramp, bands } = topic.map}
		<div class="min-w-0" {@attach whenNear}>
			{#if !near || regionPending || raster.state === 'pending'}
				<div data-map-pending class="h-80 lg:h-150">
					<Skeleton class="size-full rounded-none" />
				</div>
			{:else}
				<ProfileMap
					{region}
					valueRaster={raster.url}
					noResultRaster={raster.none}
					{breaks}
					{ramp}
					alt={alt(name)}
					missing={raster.state === 'busy' ? m.profile_map_busy() : undefined}
					padding={wide.current ? { top: 48, bottom: 160, right: 48, left: CARD_PX + 24 } : 24}
					class="h-80 lg:h-150"
				>
					{#snippet legend()}
						<div
							class="bg-card text-card-foreground px-5 py-3 lg:absolute lg:right-4 lg:bottom-9 lg:w-max lg:max-w-md lg:rounded-xl lg:border lg:px-3 lg:py-2.5 lg:shadow-sm"
						>
							<ClassLegend {title} {subtitle} {bands} {ramp} horizon={raster.horizon} />
						</div>
					{/snippet}
				</ProfileMap>
			{/if}
		</div>
	{/if}
</section>

<style>
	/* Over the map once there is one, or its placeholder: a map that cannot be drawn
	   leaves the card in the page's flow, with the line that says so under it. */
	@media (min-width: 64rem) {
		.profile-topic:has(:global(figure), [data-map-pending]) > .profile-card {
			position: absolute;
			top: 1.5rem;
			left: 1.5rem;
			z-index: 10;
			width: 25rem;
			max-height: calc(100% - 3rem);
			overflow-y: auto;
			padding: 1.25rem 1.5rem;
			border: 1px solid var(--border);
			border-radius: var(--radius-xl);
			background: var(--card);
			box-shadow: var(--shadow-sm);
		}
	}
</style>
