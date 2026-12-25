<script lang="ts">
	// Test seam: a page with the shared map, and the root layout's place for it.
	import { CircleLayer, GeoJSONSource } from 'svelte-maplibre-gl';
	import { mapStage } from './mapStage.svelte.js';
	import StagedMap from './StagedMap.svelte';

	let { page, place }: { page: string | null; place: string } = $props();
</script>

{#key page}
	{#if page}
		<StagedMap {place} class="h-60 w-80">
			<GeoJSONSource data={{ type: 'FeatureCollection', features: [] }}>
				<CircleLayer />
			</GeoJSONSource>
		</StagedMap>
	{/if}
{/key}
<mapStage.component />
