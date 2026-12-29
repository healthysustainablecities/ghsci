<script lang="ts">
	// Test seam: a page with the shared map, and the root layout's place for it.
	import type { FeatureCollection } from 'geojson';
	import type { Map as MlMap } from 'maplibre-gl';
	import { CircleLayer, GeoJSONSource } from 'svelte-maplibre-gl';
	import { mapStage } from './mapStage.svelte.js';
	import StagedMap from './StagedMap.svelte';
	import StudyAreaGround from './StudyAreaGround.svelte';

	let {
		page,
		place,
		area,
		onmap
	}: {
		page: string | null;
		place: string;
		area?: FeatureCollection;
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
			{#if area}
				<!-- As on the two pages: Analysis alone letters the names anew here. -->
				<StudyAreaGround {area} brightNames={page === 'analysis'} />
			{/if}
			<GeoJSONSource data={{ type: 'FeatureCollection', features: [] }}>
				<CircleLayer />
			</GeoJSONSource>
		</StagedMap>
	{/if}
{/key}
<mapStage.component />
