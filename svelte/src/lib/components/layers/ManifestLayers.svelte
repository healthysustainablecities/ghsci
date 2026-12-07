<script lang="ts">
	// The pipeline's produced layers, rendered INSIDE an existing BaseMap.
	//
	// The Analysis workspace draws input layers and indicator results in ONE map,
	// the rule ArcGIS Map Viewer applies, where analysis output lands in the same
	// Layers pane as its inputs.
	//
	// Vector layers are declared declaratively via svelte-maplibre-gl. Hover is the
	// map's one controller, owned by the results map, which hit-tests these layers
	// under its own.
	import GeoJsonLayer from './GeoJsonLayer.svelte';
	import MvtLayer from './MvtLayer.svelte';
	import RasterLayer from './RasterLayer.svelte';
	import { topSurface } from './surfaces';
	import { BackgroundLayer } from 'svelte-maplibre-gl';
	import AoiLayer from '#lib/components/map/AoiLayer.svelte';
	import type { LayerManifestEntry } from '#lib/api/layers.js';

	type VisibleLayer = LayerManifestEntry & { visible: boolean; shownAt?: number };

	let {
		projectId,
		layers,
		version = null,
		regionFetchable = true,
		regionFallbackGeometry = null
	}: {
		projectId: string;
		layers: VisibleLayer[];
		version?: string | null;
		/** Forwarded to the region's AoiLayer. False while a subprocess holds the
		 *  project DB: the geojson endpoint 409s then, and this is the path that
		 *  actually asks for it during a rebuild — the manifest still serves the
		 *  PREVIOUS generation's entries, so the region layer is mounted and fetching
		 *  while the answer cannot be anything but a 409. */
		regionFetchable?: boolean;
		/** Forwarded to the region's AoiLayer — the boundary to draw when the fetch
		 *  above is off, so a rebuild does not blank the study area. */
		regionFallbackGeometry?: GeoJSON.Geometry | null;
	} = $props();

	// Back-to-front: lower z_index drawn first (polygons under points/lines).
	const ordered = $derived([...layers].sort((a, b) => a.z_index - b.z_index));
	// Of the layers that paint the whole city, only the one switched on last is
	// drawn: the others would be hidden under it, and say so in the panel.
	const top = $derived(topSurface(layers));
	// Where a raster goes in the draw order. A layer switched on later is added on
	// top of the map, and a picture of the whole city there would hide every line
	// and point; it is placed before this mark, which is under all of them.
	const UNDER_VECTORS = 'input-layers:floor';
</script>

<BackgroundLayer id={UNDER_VECTORS} layout={{ visibility: 'none' }} />
{#each ordered as layer (layer.type_slug)}
	{#if layer.visible && (!layer.surface || layer.type_slug === top)}
		{#if layer.type_slug === 'region'}
			<!-- The region IS the AOI: render the canonical depiction — solid analysis
				 boundary + dashed acquisition halo — the SAME pair the Region settings
				 preview draws, instead of a generic single line. Turning Region on in the
				 input layers shows the whole depiction; there is no half a region. -->
			<AoiLayer
				{projectId}
				{version}
				enabled={regionFetchable}
				fallbackGeometry={regionFallbackGeometry}
			/>
		{:else if layer.transport === 'geojson'}
			<!-- Its URL, `geojson_url`, already names the generation. -->
			<GeoJsonLayer {projectId} {layer} />
		{:else if layer.transport === 'mvt'}
			<MvtLayer {layer} {version} />
		{:else if layer.transport === 'raster'}
			<RasterLayer {projectId} {layer} beforeId={UNDER_VECTORS} />
		{/if}
	{/if}
{/each}
