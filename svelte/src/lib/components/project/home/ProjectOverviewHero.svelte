<script lang="ts">
	import { ArrowRight, MapPin } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import type { Condition } from '#lib/workflow/vocabulary.js';
	import { cn } from '#lib/utils.js';
	import ProjectRegionPreview from './ProjectRegionPreview.svelte';

	// The dashboard's hero: the study area itself, with the project's identity and
	// its single next action laid over it. The map used to be a 208px strip below a
	// header — the one thing that makes this a map app, sized like a form field.
	//
	// The map's content is unchanged from that strip (region solid, buffer dashed,
	// "Edit region" in its corner). Painting the PREPARED layers here — the real
	// street network instead of an outline — is the intended next step; the archives
	// already exist as immutable PMTiles and ManifestLayers already draws them on
	// Analysis. It is deferred because it puts a tile fetch on the landing page, and
	// swapping it in changes nothing below.
	let {
		name,
		meta = [],
		condition,
		conditionLabel,
		action,
		editHref,
		hasRegion = false,
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false
	}: {
		name: string;
		meta?: string[];
		condition: Condition;
		conditionLabel: string;
		action: { label: string; href: string };
		editHref: string;
		hasRegion?: boolean;
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
	} = $props();

	// One height for both the map and the not-yet-a-region panel, so choosing a
	// study area never makes the page jump.
	const HEIGHT = 'h-[46vh] min-h-[320px] md:h-[52vh] md:max-h-[620px]';

	// The title band occupies the lower third, so the fit reserves it: without this
	// the AOI centres in the whole box and the geometry runs on underneath the type.
	// Padding is asymmetric, not a bigger uniform number — a uniform value would
	// shrink the region on every side to clear one of them.
	const FIT_PADDING = { top: 28, right: 28, left: 28, bottom: 168 };
</script>

<section class="relative isolate" aria-label="Study area">
	<div class={HEIGHT}>
		{#if hasRegion || loading}
			<ProjectRegionPreview
				{regionGeometry}
				{bufferGeometry}
				{bbox}
				{loading}
				{editHref}
				heightClass="h-full"
				fitPadding={FIT_PADDING}
				attributionPosition="top-left"
			/>
		{:else}
			<!-- No region yet. A graticule rather than a world view: an unset study
				 area is not "the whole planet", and a blank canvas reads as a failure
				 to load. Same height as the map, so nothing shifts when one appears. -->
			<div
				class="bg-muted/20 text-muted-foreground flex h-full flex-col items-center justify-center gap-2"
				style="background-image:
					repeating-linear-gradient(to right, color-mix(in oklch, var(--border) 65%, transparent) 0 1px, transparent 1px 64px),
					repeating-linear-gradient(to bottom, color-mix(in oklch, var(--border) 65%, transparent) 0 1px, transparent 1px 64px);"
			>
				<MapPin class="size-6 opacity-60" aria-hidden="true" />
				<p class="text-sm">No study area yet</p>
			</div>
		{/if}
	</div>

	<!-- The scrim resolves to --background in whatever theme is active, so the
		 overlay text is plain text-foreground rather than white-on-arbitrary-pixels.
		 Two numbers tune it, and they are independent:
		   `h-1/2`     how far up the hero the fade reaches at all
		   `from-25%`  where within the scrim the fade starts (below it: solid)
		 Both were pulled down from 2/3 / 40%: the fade was climbing far enough up
		 to wash out the middle of the study area, which is the one thing the hero
		 exists to show. The solid band still sits under the type — that is the
		 floor, since at a plain three-stop gradient the coastline was legible
		 through the project name. Lower `from-25%` further and it will be again. -->
	<div
		aria-hidden="true"
		class="from-background via-background/75 pointer-events-none absolute inset-x-0 bottom-0 h-1/2 bg-gradient-to-t from-25% to-transparent"
	></div>

	<div class="pointer-events-none absolute inset-x-0 bottom-0">
		<!-- pb clears the map's compact attribution control, which sits in the
			 bottom-right corner: at pb-6 the primary action landed on top of it. -->
		<div class="mx-auto flex max-w-5xl flex-wrap items-end justify-between gap-4 px-6 pb-10">
			<div class="min-w-0">
				<h1 class="truncate text-3xl font-semibold tracking-[-0.02em] md:text-5xl">
					{name || 'Unnamed project'}
				</h1>
				<!-- One line of text, not a row of bordered chips: three words in three
					 boxes is three units of chrome competing with the words. -->
				<div class="text-muted-foreground mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm">
					{#each meta as segment, index (segment)}
						{#if index > 0}<span aria-hidden="true" class="opacity-50">·</span>{/if}
						<span class="tabular-nums">{segment}</span>
					{/each}
					<!-- No pill until the condition is actually known: an empty label means
						 the state query has not answered, and a dot with a confident word
						 would be a claim rather than a report. -->
					{#if conditionLabel}
						{#if meta.length}<span aria-hidden="true" class="opacity-50">·</span>{/if}
						<span class="flex items-center gap-1.5">
							<span
								class={cn('size-2 shrink-0 rounded-full', conditionDotClass(condition))}
								aria-hidden="true"
							></span>
							<span class={cn('font-medium', conditionTextClass(condition))}>{conditionLabel}</span>
						</span>
					{/if}
				</div>
			</div>

			<Button href={action.href} data-role="next-action" class="pointer-events-auto shrink-0">
				{action.label}
				<ArrowRight class="size-4" aria-hidden="true" />
			</Button>
		</div>
	</div>
</section>
