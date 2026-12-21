<script lang="ts">
	// Test stub for ProfileMap: no MapLibre/WebGL. Its data as attributes, and the
	// legend it was given.
	import type { Snippet } from 'svelte';

	let {
		region,
		valueRaster,
		noResultRaster = null,
		breaks,
		alt,
		missing,
		legend
	}: {
		region: unknown;
		valueRaster: string | null;
		noResultRaster?: string | null;
		breaks: number[];
		alt: string;
		missing?: string;
		legend: Snippet;
	} = $props();
</script>

<div
	data-testid="profile-map"
	data-region={JSON.stringify(region)}
	data-value-raster={valueRaster}
	data-no-result-raster={noResultRaster}
	data-missing={missing}
	data-breaks={breaks.join(',')}
	role="img"
	aria-label={alt}
></div>
{@render legend()}
