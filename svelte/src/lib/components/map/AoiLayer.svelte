<script lang="ts">
	// Reusable AOI layer for any declarative (svelte-maplibre-gl) map. Renders the
	// project's region as the canonical AOI depiction: ONE `region` GeoJSON source
	// split into a SOLID boundary line + a DASHED buffer line by the `buffered_from`
	// property. The map's input layers draw the region with it (`ManifestLayers`); the
	// styling lives once in `#lib/components/map/aoi.js`.
	import { GeoJSONSource, LineLayer } from 'svelte-maplibre-gl';
	import { layerGeojsonQuery } from '#lib/api/layers.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { resolveLayerStyle } from '#lib/components/layers/layerCatalog.js';
	import {
		AOI_BUFFER_FILTER,
		AOI_REGION_FILTER,
		aoiBufferLinePaint,
		aoiRegionLinePaint,
		geometryCollection
	} from '#lib/components/map/aoi.js';

	// `showBuffer` toggles the dashed acquisition halo. The input layers draw it
	// (default); the results overlay frames + draws the real analysis boundary only.
	let {
		projectId,
		version = null,
		showBuffer = true,
		enabled = true,
		fallbackGeometry = null
	}: {
		projectId: string;
		version?: string | null;
		showBuffer?: boolean;
		/** Skip the fetch. The geojson endpoint 409s while a SUBPROCESS holds the
		 *  project DB (i.e. all of data preparation), so asking during a rebuild is
		 *  guaranteed noise — three retries that cannot succeed. */
		enabled?: boolean;
		/** Drawn when the real region GeoJSON isn't available. The draft config's
		 *  previewed boundary keeps the study area visible through a rebuild, which
		 *  is the one phase the fetch above cannot serve. */
		fallbackGeometry?: GeoJSON.Geometry | null;
	} = $props();

	const features = layerGeojsonQuery(
		() => projectId,
		() => 'region',
		() => enabled,
		() => version
	);

	// The region is a layer like any other: the layer panel's styling menu offers it a
	// colour, width and opacity. With no override this is the canonical AOI style.
	const regionStyle = $derived(resolveLayerStyle('region', undefined, prefsStore.prefs));
</script>

{#if features.data}
	<!-- promoteId='_id' keeps the boundary's hover/tooltip working (same key scheme
	     as GeoJsonLayer). The SOLID boundary keeps the `region:line` id, which is
	     what paintLayerIds('region', 'line') gives the hover controller. -->
	<GeoJSONSource id="region" data={features.data} promoteId="_id">
		<LineLayer
			id="region:line"
			filter={AOI_REGION_FILTER}
			paint={aoiRegionLinePaint(regionStyle, themeStore.resolved)}
		/>
		<!-- Buffer halo: the boundary's OWN paint, dashed. One row in the input-layer
			 box toggles and styles the pair, so they must read as one thing — colour,
			 width and opacity all come from the same resolved region style. -->
		{#if showBuffer}
			<LineLayer
				id="region:buffer"
				filter={AOI_BUFFER_FILTER}
				paint={aoiBufferLinePaint(regionStyle, themeStore.resolved)}
			/>
		{/if}
	</GeoJSONSource>
{:else if fallbackGeometry}
	<!-- The draft preview, drawn with the SAME canonical paint so the boundary looks
	     identical wherever it comes from, and no buffer: the draft has none. Its OWN
	     source and layer ids: two AoiLayers can be mounted at once (ManifestLayers' and
	     the results map's stand-in), and a second `region` source throws `Source "region"
	     already exists.`, silently losing a layer. -->
	<GeoJSONSource id="region-preview" data={geometryCollection(fallbackGeometry)}>
		<LineLayer
			id="region-preview:line"
			paint={aoiRegionLinePaint(regionStyle, themeStore.resolved)}
		/>
	</GeoJSONSource>
{/if}
