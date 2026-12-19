<script lang="ts">
	// Test seam: BaseMap's `map` is bindable, which `render` cannot reach, so this
	// hands the live map to the test.
	import type { Map as MlMap } from 'maplibre-gl';
	import BaseMap from './BaseMap.svelte';

	let { viewControl = true, onmap }: { viewControl?: boolean; onmap: (map: MlMap) => void } =
		$props();
	let map = $state<MlMap | undefined>();
	$effect(() => {
		if (map) onmap(map);
	});
</script>

<BaseMap bind:map {viewControl} showStyleControl />
