<script lang="ts">
	// Single MapLibre map for the Explore view: a shared vector basemap wrapping the
	// pipeline's produced layers. The layer rendering + hover live in ManifestLayers
	// so the Analysis workspace can mount the same layers inside ITS map alongside
	// the indicator results.
	import type { Map as MlMap } from 'maplibre-gl';
	import BaseMap from '$lib/components/map/BaseMap.svelte';
	import ManifestLayers from './ManifestLayers.svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	let {
		projectId,
		layers,
		bbox = null,
		regionLoading = false,
		version = null
	}: {
		projectId: string;
		layers: VisibleLayer[];
		bbox?: [number, number, number, number] | null;
		regionLoading?: boolean;
		version?: string | null;
	} = $props();

	let map = $state<MlMap>();

	// Framing + reveal are owned by BaseMap (shared MapCamera): fit once per project
	// (preserving the user's pan/zoom within a project; a project switch re-frames),
	// under a curtain that lifts only when the camera has settled.
</script>

<BaseMap
	bind:map
	contentBounds={bbox}
	autoFit
	reveal
	fitKey={projectId}
	loading={regionLoading}
	showFitControl
	showStyleControl
>
	<ManifestLayers {projectId} {map} {layers} {version} />
</BaseMap>
