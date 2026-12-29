<script lang="ts">
	// Test seam: BaseMap's `map` is bindable, which `render` cannot reach, so this
	// hands the live map to the test.
	import type { FeatureCollection } from 'geojson';
	import type { Map as MlMap } from 'maplibre-gl';
	import BaseMap from './BaseMap.svelte';
	import StudyAreaGround from './StudyAreaGround.svelte';

	let {
		viewControl = true,
		area,
		onmap
	}: { viewControl?: boolean; area?: FeatureCollection; onmap: (map: MlMap) => void } = $props();
	let map = $state<MlMap | undefined>();
	$effect(() => {
		if (map) onmap(map);
	});
</script>

<BaseMap bind:map {viewControl} showStyleControl>
	{#if area}
		<StudyAreaGround {area} brightNames />
	{/if}
</BaseMap>
