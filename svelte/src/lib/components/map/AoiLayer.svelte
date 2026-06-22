<script lang="ts">
	// Reusable AOI layer for any declarative (svelte-maplibre-gl) map. Renders the
	// project's region as the canonical AOI depiction: ONE `region` GeoJSON source
	// split into a SOLID boundary line + a DASHED buffer line by the `buffered_from`
	// property. Drop-in replacement for the generic region layer in Explore; the
	// styling lives once in `$lib/components/map/aoi`.
	import { GeoJSONSource, LineLayer } from 'svelte-maplibre-gl';
	import { layerGeojsonQuery } from '$lib/api/layers';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import {
		AOI_BUFFER_FILTER,
		AOI_REGION_FILTER,
		aoiBufferLinePaint,
		aoiRegionLinePaint
	} from '$lib/components/map/aoi';

	// `showBuffer` toggles the dashed acquisition halo. Explore draws it (default);
	// Results frames + draws the real analysis boundary only.
	let { projectId, showBuffer = true }: { projectId: string; showBuffer?: boolean } = $props();

	const features = layerGeojsonQuery(
		() => projectId,
		() => 'region'
	);

	// Respect the global zoom-scaling preference (live-applied via RawLayer diff),
	// but the AOI hue/dash are canonical — not per-layer overridable — so the
	// depiction stays identical everywhere.
	const zoomScaling = $derived(prefsStore.prefs.zoomScaling);
</script>

{#if features.data}
	<!-- promoteId='_id' keeps the boundary's hover/tooltip working (same key scheme
	     as GeoJsonLayer). The SOLID boundary keeps the `region:line` id so Explore's
	     interactiveLayerIds/paintLayerIds('region','line') hit-test is unchanged. -->
	<GeoJSONSource id="region" data={features.data} promoteId="_id">
		<LineLayer
			id="region:line"
			filter={AOI_REGION_FILTER}
			paint={aoiRegionLinePaint(zoomScaling)}
		/>
		<!-- Buffer halo: dashed, lighter, non-interactive. -->
		{#if showBuffer}
			<LineLayer
				id="region:buffer"
				filter={AOI_BUFFER_FILTER}
				paint={aoiBufferLinePaint(zoomScaling)}
			/>
		{/if}
	</GeoJSONSource>
{/if}
