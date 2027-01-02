<script lang="ts">
	// Test stub for ProfileMap: no MapLibre/WebGL. Its data as attributes.
	import type { ComponentProps } from 'svelte';
	import type ProfileMap from '#lib/components/project/home/ProfileMap.svelte';

	let {
		region,
		measure,
		raster,
		pin = null,
		credits = [],
		padding,
		answered = false,
		bare = false
	}: ComponentProps<typeof ProfileMap> = $props();
</script>

<div
	data-testid="profile-map"
	data-region={JSON.stringify(region)}
	data-title={measure?.title}
	data-value-raster={raster.url}
	data-no-result-raster={raster.none}
	data-state={raster.state}
	data-counted={JSON.stringify({
		legend: raster.own?.legend.fullName ?? null,
		tally: raster.tally,
		resultSetId: raster.resultSetId
	})}
	data-pin={pin ? `${pin.lon},${pin.lat}` : undefined}
	data-credits={credits.length}
	data-padding={JSON.stringify(padding)}
	data-answered={answered}
	data-bare={bare}
></div>
