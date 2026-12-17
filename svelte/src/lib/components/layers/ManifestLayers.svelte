<script lang="ts">
	// The pipeline's produced layers, rendered INSIDE an existing BaseMap.
	//
	// The Analysis workspace draws input layers and indicator results in ONE map,
	// the rule ArcGIS Map Viewer applies, where analysis output lands in the same
	// Layers pane as its inputs.
	//
	// Vector layers are declared declaratively via svelte-maplibre-gl. Hover is the
	// map's one controller, owned by the results map, which hit-tests these layers
	// under its own; a raster layer joins it through `hover`.
	import GeoJsonLayer from './GeoJsonLayer.svelte';
	import MvtLayer from './MvtLayer.svelte';
	import RasterInputLayer from './RasterInputLayer.svelte';
	import { poiFilter } from './poiCategories';
	import { topSurface, UNDER_VECTORS } from './surfaces';
	import AoiLayer from '#lib/components/map/AoiLayer.svelte';
	import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
	import type { LayerManifestEntry } from '#lib/api/layers.js';
	import type { SvelteMap } from 'svelte/reactivity';

	type VisibleLayer = LayerManifestEntry & {
		visible: boolean;
		shownAt?: number;
		hiddenCategories?: string[];
	};
	const hiddenFilter = (layer: VisibleLayer) =>
		poiFilter(new Set(layer.hiddenCategories)) ?? undefined;

	let {
		projectId,
		layers,
		version = null,
		regionFetchable = true,
		regionFallbackGeometry = null,
		hover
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
		/** The map's hover registrations, which a raster layer joins. */
		hover?: SvelteMap<string, HoverLayer>;
	} = $props();

	// Back-to-front: lower z_index drawn first (polygons under points/lines).
	const ordered = $derived([...layers].sort((a, b) => a.z_index - b.z_index));
	// Of the layers that paint the whole city, only the one switched on last is
	// drawn: the others would be hidden under it, and say so in the panel.
	const top = $derived(topSurface(layers));
</script>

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
			<GeoJsonLayer {projectId} {layer} filter={hiddenFilter(layer)} />
		{:else if layer.transport === 'mvt'}
			<MvtLayer {layer} {version} filter={hiddenFilter(layer)} />
		{:else if layer.transport === 'raster' && layer.raster_url}
			<!-- No `raster_url` until its file is written: nothing to draw yet. -->
			<RasterInputLayer {layer} url={layer.raster_url} beforeId={UNDER_VECTORS} {hover} />
		{/if}
	{/if}
{/each}
