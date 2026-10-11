<script lang="ts">
	import type { Snippet } from 'svelte';
	import { innerWidth } from 'svelte/reactivity/window';
	import { MapPin } from '@lucide/svelte';
	import ProjectRegionPreview from './ProjectRegionPreview.svelte';

	// The dashboard's hero: the study area itself, with the project card (identity,
	// condition, the one next action) floating over it. On a wide screen the card
	// sits on the right and the map frames the region in the space left of it; on a
	// narrow one the card follows the map, overlapping its fade.
	//
	// The map's content is unchanged (region solid, buffer dashed). Painting the
	// PREPARED layers here — the real street network instead of an outline — is the
	// intended next step; the archives already exist as immutable PMTiles and
	// ManifestLayers already draws them on Analysis. It is deferred because it puts
	// a tile fetch on the landing page, and swapping it in changes nothing below.
	let {
		hasRegion = false,
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		children
	}: {
		hasRegion?: boolean;
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		children: Snippet;
	} = $props();

	// One box for both the map and the not-yet-a-region panel, so choosing a study
	// area never makes the page jump. Narrow: a band of its own height above the
	// card. Wide: the whole hero, which is at least as tall as the card.
	const HEIGHT = 'relative h-[46vh] min-h-[320px] lg:absolute lg:inset-0 lg:h-auto lg:min-h-0';

	// The card column, as laid out below: the page's max width, its gutter, and the
	// card's width. Changing one of these without the others puts the region under
	// the card.
	const PAGE_MAX = 1320;
	const GUTTER = 24;
	const CARD = 420;
	const WIDE = 1024; // Tailwind `lg`, where the card moves onto the map

	const wide = $derived((innerWidth.current ?? WIDE) >= WIDE);
	// Wide: reserve the card's column on the right (plus the page margin beyond the
	// centred max width) and the fade at the bottom. Narrow: the card is below the
	// map, so only the fade needs clearing. Padding is asymmetric rather than one
	// bigger number, which would shrink the region on every side to clear one.
	const fitPadding = $derived(
		wide
			? {
					top: 40,
					left: 40,
					bottom: 140,
					right: Math.max(0, ((innerWidth.current ?? WIDE) - PAGE_MAX) / 2) + GUTTER + CARD + 40
				}
			: { top: 24, left: 24, right: 24, bottom: 96 }
	);
</script>

<section class="relative isolate lg:min-h-[600px]" aria-label="Study area">
	<div class={HEIGHT}>
		{#if hasRegion || loading}
			<ProjectRegionPreview
				{regionGeometry}
				{bufferGeometry}
				{bbox}
				{loading}
				heightClass="h-full"
				{fitPadding}
				fitKey={wide ? 'wide' : 'narrow'}
				attributionPosition="top-left"
			/>
		{:else}
			<!-- No region yet. A graticule rather than a world view: an unset study
				 area is not "the whole planet", and a blank canvas reads as a failure
				 to load. Same box as the map, so nothing shifts when one appears. -->
			<div
				class="bg-muted/20 text-muted-foreground flex h-full flex-col items-center justify-center gap-2 lg:items-start lg:pl-[12%]"
				style="background-image:
					repeating-linear-gradient(to right, color-mix(in oklch, var(--border) 65%, transparent) 0 1px, transparent 1px 64px),
					repeating-linear-gradient(to bottom, color-mix(in oklch, var(--border) 65%, transparent) 0 1px, transparent 1px 64px);"
			>
				<MapPin class="size-6 opacity-60" aria-hidden="true" />
				<p class="text-sm">No study area yet</p>
			</div>
		{/if}
		<!-- The fade resolves to --background in whatever theme is active. It starts
			 solid low down and clears by mid-height, so the study area keeps its
			 contrast while the content below rises out of the map. -->
		<div
			aria-hidden="true"
			class="from-background via-background/75 pointer-events-none absolute inset-x-0 bottom-0 h-1/3 bg-gradient-to-t from-20% to-transparent lg:h-2/5"
		></div>
	</div>

	<div
		class="relative mx-auto -mt-16 px-4 lg:mt-0 lg:flex lg:justify-end lg:px-6 lg:pt-7 lg:pb-20"
		style:max-width={`${PAGE_MAX}px`}
	>
		<div class="w-full lg:w-[420px]">
			{@render children()}
		</div>
	</div>
</section>
