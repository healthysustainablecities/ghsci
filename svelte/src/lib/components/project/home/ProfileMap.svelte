<script lang="ts">
	// A fixed map of one value raster over the study area, with its legend: a picture,
	// not a control, but for the way back from an address it zoomed to. It fetches nothing of its own beyond the raster it is given, and
	// MapLibre loads only once one is on the page. A missing raster is a line of text.
	import type { Geometry } from 'geojson';
	import type { PaddingOptions } from 'maplibre-gl';
	import type { Snippet } from 'svelte';
	import { useRasterTileJson } from '#lib/api/layers.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';

	let {
		region,
		valueRaster,
		breaks,
		ramp,
		noResultRaster = null,
		legend,
		overlay,
		alt,
		pin = null,
		missing = m.profile_map_missing(),
		padding = 24,
		pinPadding = padding,
		class: className
	}: {
		/** The study area: framed, and drawn as a line. */
		region: Geometry | null;
		/** The raster's TileJSON address; null when there is none, and then the map is
		 *  the no-result squares alone, if any. */
		valueRaster: string | null;
		/** Class breaks, in the raster's unit, and one colour more than breaks. */
		breaks: number[];
		ramp: string[];
		/** The squares with no result, as a raster of their own. */
		noResultRaster?: string | null;
		/** Under the map, unless it places itself over it. */
		legend: Snippet;
		/** Shown with the map and not without it: placed by itself, over or after it. */
		overlay?: Snippet;
		alt: string;
		pin?: { lon: number; lat: number } | null;
		/** What stands in for a map that cannot be drawn. */
		missing?: string;
		/** Room kept free around the study area, e.g. for a legend over the map. */
		padding?: number | PaddingOptions;
		/** The same around the pin, which the map zooms to. */
		pinPadding?: number | PaddingOptions;
		/** Sizes the map itself. */
		class?: string;
	} = $props();

	// A city where no point reached the destination has only its no-result squares.
	const drawn = $derived(valueRaster ?? noResultRaster);
	const tileJson = useRasterTileJson(() => drawn);
</script>

{#if !region || !drawn || tileJson.failed}
	<p class="text-muted-foreground p-4 text-sm">{missing}</p>
{:else}
	<figure class="relative flex min-w-0 flex-col lg:h-full">
		<div class={cn('relative grow', className)}>
			<DeferredComponent
				load={() => import('./ProfileMapImplementation.svelte')}
				props={{ region, valueRaster, breaks, ramp, noResultRaster, pin, padding, pinPadding }}
				failureTitle={m.boundary_map_failed()}
			>
				{#snippet pending()}
					<Skeleton class="absolute inset-0 rounded-none" />
				{/snippet}
			</DeferredComponent>
			<!-- The picture's name. Beside the map, not around it: the basemap credit in
				 there holds links, which a picture's own content cannot. -->
			<div role="img" aria-label={alt} class="pointer-events-none absolute inset-0"></div>
		</div>
		<figcaption>{@render legend()}</figcaption>
	</figure>
	{@render overlay?.()}
{/if}
