<script lang="ts">
	// Single MapLibre map for the Explore view: an OSM basemap with one source +
	// paint layers per visible pipeline layer, drawn back-to-front by z_index.
	// Vector layers are declared declaratively via svelte-maplibre-gl.
	import 'maplibre-gl/dist/maplibre-gl.css';
	import type { Map as MlMap } from 'maplibre-gl';
	import { MapLibre } from 'svelte-maplibre-gl';
	import { OSM_STYLE } from './basemap';
	import GeoJsonLayer from './GeoJsonLayer.svelte';
	import MvtLayer from './MvtLayer.svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	let {
		projectId,
		layers,
		bbox = null,
		version = null
	}: {
		projectId: string;
		layers: VisibleLayer[];
		bbox?: [number, number, number, number] | null;
		version?: string | null;
	} = $props();

	let map = $state<MlMap>();

	// Fit to the region bbox once the map and bbox are both available.
	let fitted = false;
	$effect(() => {
		if (!map || !bbox || fitted) return;
		map.fitBounds(
			[
				[bbox[0], bbox[1]],
				[bbox[2], bbox[3]]
			],
			{ padding: 40, maxZoom: 14, animate: false }
		);
		fitted = true;
	});

	// Back-to-front: lower z_index drawn first (polygons under points/lines).
	const ordered = $derived([...layers].sort((a, b) => a.z_index - b.z_index));
</script>

<MapLibre
	bind:map
	style={OSM_STYLE}
	class="h-full w-full"
	center={[0, 20]}
	zoom={1}
	onerror={(e) => console.error('Map error:', e.error)}
>
	{#each ordered as layer (layer.type_slug)}
		{#if layer.visible}
			{#if layer.transport === 'geojson'}
				<GeoJsonLayer {projectId} {layer} />
			{:else if layer.transport === 'mvt'}
				<MvtLayer {layer} {version} />
			{/if}
		{/if}
	{/each}
</MapLibre>
