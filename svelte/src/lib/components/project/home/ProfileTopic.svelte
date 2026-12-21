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
	import { accessViewQuery } from '#lib/api/access.js';
	import { statusOf } from '#lib/api/submit.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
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
		analysisHref,
		flip = false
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
		/** The map on the left, where there is room for two columns. */
		flip?: boolean;
	} = $props();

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
	const rasterUrl = (key: string | null | undefined) =>
		key ? `/api/v1/projects/${projectId}/rasters/${key}.json` : null;
	const raster = $derived<GridRaster & { none: string | null }>(
		accessKey
			? {
					url: rasterUrl(view.data?.distance_raster_key),
					none: rasterUrl(view.data?.no_result_raster_key),
					state: view.isPending
						? 'pending'
						: unsettled && view.data === undefined && statusOf(view.error) === 409
							? 'busy'
							: 'ready'
				}
			: { ...gridRaster, none: null }
	);
	const headingId = $derived(`profile-topic-${topic.id}`);
</script>

<section
	aria-labelledby={headingId}
	data-testid="profile-topic"
	class="grid gap-8 border-b px-5 py-10 lg:grid-cols-2 lg:gap-11 lg:px-14 lg:py-11"
>
	<div class={cn('min-w-0', flip && 'lg:order-last')}>
		<h2 id={headingId} class="text-xl font-semibold tracking-[-0.01em] text-balance">
			{topic.title}
		</h2>
		<p class="text-muted-foreground mt-2 max-w-lg text-sm">{topic.intro}</p>
		<dl class="mt-4 max-w-lg border-t">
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
		<div class="min-w-0 self-start" {@attach whenNear}>
			{#if !near || regionPending || raster.state === 'pending'}
				<Skeleton class="h-105 rounded-xl" />
			{:else}
				<ProfileMap
					{region}
					valueRaster={raster.url}
					noResultRaster={raster.none}
					{breaks}
					{ramp}
					alt={alt(name)}
					missing={raster.state === 'busy' ? m.profile_map_busy() : undefined}
					class="h-105 overflow-hidden rounded-xl border"
				>
					{#snippet legend()}
						<div class="mt-2 max-w-md">
							<ClassLegend {title} {subtitle} {bands} {ramp} noRoute={accessKey !== null} />
						</div>
					{/snippet}
				</ProfileMap>
			{/if}
		</div>
	{/if}
</section>
