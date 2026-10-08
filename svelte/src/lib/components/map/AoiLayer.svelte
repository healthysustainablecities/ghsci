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
		aoiRegionLinePaint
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

	// The fallback gets its OWN source and layer ids, and that is not cosmetic.
	// Two AoiLayers can be mounted at once — ManifestLayers draws the manifest's
	// `region` entry while a second instance draws the stand-in boundary — and
	// the second to mount throws `Source "region" already exists.`, silently losing
	// a layer. The real path used to be self-limiting because it waited on a fetch;
	// the fallback resolves from a warm cache on the FIRST frame, which is enough to
	// lose that race. Distinct ids remove the hazard instead of timing it.
	const preview = $derived<GeoJSON.FeatureCollection | null>(
		fallbackGeometry
			? {
					type: 'FeatureCollection',
					features: [{ type: 'Feature', geometry: fallbackGeometry, properties: {} }]
				}
			: null
	);

	// Respect the global zoom-scaling preference (live-applied via RawLayer diff).
	const zoomScaling = $derived(prefsStore.prefs.zoomScaling);
	// The region is a layer like any other: the Preferences route and the layer
	// panel's styling menu both offer it a colour, width and opacity. They wrote
	// overrides that nothing read, because the AOI paint was pinned to its
	// constants — setting the boundary's width did nothing. Resolving here restores
	// the promise; with no override this returns the catalog entry, which IS the
	// canonical AOI style, so the default depiction is unchanged.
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
			paint={aoiRegionLinePaint(zoomScaling, regionStyle, themeStore.resolved)}
		/>
		<!-- Buffer halo: the boundary's OWN paint, dashed. One row in the input-layer
			 box toggles and styles the pair, so they must read as one thing — colour,
			 width and opacity all come from the same resolved region style. -->
		{#if showBuffer}
			<LineLayer
				id="region:buffer"
				filter={AOI_BUFFER_FILTER}
				paint={aoiBufferLinePaint(zoomScaling, regionStyle, themeStore.resolved)}
			/>
		{/if}
	</GeoJSONSource>
{:else if preview}
	<!-- The draft preview, drawn with the SAME canonical paint so the boundary looks
	     identical wherever it comes from. No buffer: the draft has no acquisition
	     halo, and no filter is needed since this collection holds only the boundary. -->
	<GeoJSONSource id="region-preview" data={preview}>
		<LineLayer
			id="region-preview:line"
			paint={aoiRegionLinePaint(zoomScaling, regionStyle, themeStore.resolved)}
		/>
	</GeoJSONSource>
{/if}
