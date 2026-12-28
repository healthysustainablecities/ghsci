<script lang="ts">
	import type { Snippet } from 'svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import { MapPin } from '@lucide/svelte';
	import * as m from '#lib/paraglide/messages.js';
	import ProjectRegionPreview from './ProjectRegionPreview.svelte';

	// The study area itself, with the project card over it, in the frame the results take
	// after a run: the card on the right of a map that fills the page; on a phone, under it.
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

	const wide = new MediaQuery('min-width: 48rem', true);
	const large = new MediaQuery('min-width: 64rem', true);
	// Clear of the card: beside it, or where it overlaps the map's foot.
	const fitPadding = $derived(
		wide.current
			? { top: 40, left: 40, bottom: 40, right: large.current ? 460 : 396 }
			: { top: 24, left: 24, right: 24, bottom: 88 }
	);
</script>

<section class="relative isolate min-h-full" aria-label={m.region_facts_study_area()}>
	<!-- One box with or without a study area, so choosing one never moves the page. -->
	<div class="relative h-[46vh] min-h-[320px] md:absolute md:inset-0 md:h-auto">
		{#if hasRegion || loading}
			<ProjectRegionPreview
				{regionGeometry}
				{bufferGeometry}
				{bbox}
				{loading}
				heightClass="h-full rounded-none"
				{fitPadding}
				fitKey={large.current ? 'large' : wide.current ? 'wide' : 'narrow'}
				attributionPosition="top-left"
			/>
		{:else}
			<!-- No region yet. A graticule rather than a world view: an unset study
				 area is not "the whole planet", and a blank canvas reads as a failure
				 to load. Same box as the map, so nothing shifts when one appears. -->
			<div
				class="bg-muted/20 text-muted-foreground flex h-full flex-col items-center justify-center gap-2 md:items-start md:pl-[12%]"
				style="background-image:
					repeating-linear-gradient(to right, color-mix(in oklch, var(--border) 65%, transparent) 0 1px, transparent 1px 64px),
					repeating-linear-gradient(to bottom, color-mix(in oklch, var(--border) 65%, transparent) 0 1px, transparent 1px 64px);"
			>
				<MapPin class="size-6 opacity-60" aria-hidden="true" />
				<p class="text-sm">{m.region_status_idle()}</p>
			</div>
		{/if}
	</div>

	<div class="relative -mt-16 px-4 pb-4 md:mt-0 md:ml-auto md:w-93 md:p-3.5 lg:w-109">
		{@render children()}
	</div>
</section>
