<script lang="ts">
	// The study-area map: the shared BaseMap shell with the region on it and, on
	// Settings › Study area, the draw tool. Every map in the app is this one shell, so
	// theme following, error handling, the reveal curtain and the camera behave
	// here exactly as they do on the results map.
	//
	// The canonical AOI depiction: the real boundary SOLID with a faint fill, the
	// acquisition halo DASHED (`AoiGeometry`, in the paint the results map uses).
	import type * as GeoJSON from 'geojson';
	import type { ControlPosition, Map as MlMap, PaddingOptions } from 'maplibre-gl';
	import type { RegionInput } from '#lib/api/queries.js';
	import AoiGeometry from '#lib/components/map/AoiGeometry.svelte';
	import AreaOutlines from '#lib/components/map/AreaOutlines.svelte';
	import BaseMap from '#lib/components/map/BaseMap.svelte';
	import { CircleLayer, GeoJSONSource } from 'svelte-maplibre-gl';
	import RegionDrawControl from '#lib/components/region/RegionDrawControl.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';

	let {
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		fit = {},
		interactive = true,
		attributionPosition = 'bottom-right',
		refit = true,
		fitKey = 'preview',
		draw = null,
		points = null,
		areas = null,
		class: className
	}: {
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		// `padding` takes PaddingOptions as well as a number, so a caller can reserve
		// a side: the dashboard hero frames the AOI clear of its overlaid title.
		fit?: { padding?: number | PaddingOptions; maxZoom?: number };
		interactive?: boolean;
		attributionPosition?: ControlPosition;
		/** Frame the camera on a new bbox; off for a boundary the user just drew. */
		refit?: boolean;
		/** The camera frames once per key; a caller whose padding changes passes a new one. */
		fitKey?: string;
		/** The study area's draw tool. A preview that only depicts has none. */
		draw?: { bufferM: number; ondrawn: (region: RegionInput) => void } | null;
		/** Points over the area, in the results map's transit-stop paint (the stops
		 *  of a timetable, on Settings › Data sources). */
		points?: GeoJSON.FeatureCollection | null;
		/** The custom areas over the region, and their parts outside it (the
		 *  preview of Settings › Study area). */
		areas?: { areas: GeoJSON.FeatureCollection; outside: GeoJSON.FeatureCollection } | null;
		class?: string;
	} = $props();

	// The draw tool attaches to the live map, which exists only in here: a
	// deferred component passes props down, not bindings back up.
	let map = $state<MlMap | undefined>();
	// A tool is armed: the map stays flat, which is where it draws true.
	let drawing = $state(false);
	const fitOptions = $derived({ padding: fit.padding ?? 40, maxZoom: fit.maxZoom ?? 12 });
</script>

<div
	class={cn('relative h-full min-h-[420px] w-full overflow-hidden rounded-lg border', className)}
>
	<BaseMap
		bind:map
		contentBounds={bbox}
		autoFit
		autoFitOptions={fitOptions}
		{fitOptions}
		{refit}
		{fitKey}
		reveal
		{loading}
		waiting={loading ? m.map_loading() : null}
		{interactive}
		{attributionPosition}
		showFitControl={!!draw}
		viewControl={!drawing}
	>
		<AoiGeometry {regionGeometry} {bufferGeometry} />
		{#if areas}
			<AreaOutlines areas={areas.areas} outside={areas.outside} />
		{/if}
		{#if points}
			<GeoJSONSource id="preview-points" data={points}>
				<CircleLayer
					id="preview-points:circle"
					paint={{
						'circle-color': '#f59e0b',
						'circle-radius': 3.5,
						'circle-stroke-color': '#ffffff',
						'circle-stroke-width': 1
					}}
				/>
			</GeoJSONSource>
		{/if}
	</BaseMap>
	{#if draw}
		<RegionDrawControl {map} bind:drawing bufferM={draw.bufferM} ondrawn={draw.ondrawn} />
	{/if}
</div>
