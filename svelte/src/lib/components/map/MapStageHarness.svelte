<script lang="ts">
	// Test seam: a page with the shared map, and the root layout's place for it.
	import type { Map as MlMap } from 'maplibre-gl';
	import { CircleLayer, GeoJSONSource } from 'svelte-maplibre-gl';
	import { mapStage } from './mapStage.svelte.js';
	import StagedMap from './StagedMap.svelte';
	import BasemapNames from './BasemapNames.svelte';

	let {
		page,
		place,
		onmap
	}: {
		page: string | null;
		place: string;
		onmap?: (map: MlMap) => void;
	} = $props();
	let map = $state<MlMap | undefined>();
	$effect(() => {
		if (map) onmap?.(map);
	});
</script>

{#key page}
	{#if page}
		<StagedMap {place} bind:map class="h-60 w-80">
			{#if page === 'analysis'}
				<!-- As on the two pages: Analysis alone letters the names anew here. -->
				<BasemapNames />
			{/if}
			<GeoJSONSource data={{ type: 'FeatureCollection', features: [] }}>
				<CircleLayer />
			</GeoJSONSource>
		</StagedMap>
	{/if}
{/key}
<mapStage.component />
