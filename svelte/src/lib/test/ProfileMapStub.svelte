<script lang="ts">
	// Test stub for ProfileMap: no MapLibre/WebGL. Its data as attributes, the legend it
	// was given, and what stands over the map when there is one.
	import type { Snippet } from 'svelte';

	let {
		region,
		valueRaster,
		noResultRaster = null,
		breaks,
		alt,
		missing,
		legend,
		overlay,
		pin = null
	}: {
		region: unknown;
		valueRaster: string | null;
		noResultRaster?: string | null;
		breaks: number[];
		alt: string;
		missing?: string;
		legend: Snippet;
		overlay?: Snippet;
		pin?: { lon: number; lat: number } | null;
	} = $props();
</script>

<!-- A figure where the real map would draw one: what it draws from, as `ProfileMap`. -->
<svelte:element
	this={(valueRaster ?? noResultRaster) ? 'figure' : 'div'}
	data-testid="profile-map"
	data-region={JSON.stringify(region)}
	data-value-raster={valueRaster}
	data-no-result-raster={noResultRaster}
	data-missing={missing}
	data-pin={pin ? `${pin.lon},${pin.lat}` : undefined}
	data-breaks={breaks.join(',')}
	role="img"
	aria-label={alt}
></svelte:element>
{@render legend()}
{#if valueRaster}{@render overlay?.()}{/if}
