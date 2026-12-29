<script lang="ts">
	// In the dark theme on the dark basemap, a neutral grey ground on the study area,
	// just over the basemap's background: its water, parks, woods, roads and names and
	// everything the app draws stay on top. With it, a square with no value reads as
	// ground rather than as a hole in the map. Mounted inside a map (`BaseMap`).
	import type { FeatureCollection } from 'geojson';
	import type { Map as MlMap } from 'maplibre-gl';
	import { getContext } from 'svelte';
	import { getMapContext } from 'svelte-maplibre-gl';
	import { STUDY_AREA_GROUND_DARK } from '#lib/colours/index.js';
	import { AOI_REGION_FILTER } from '#lib/components/map/aoi.js';
	import { DARK_BASEMAP, NAME_PAINT, nameInk } from '#lib/components/map/basemap.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';

	let {
		area,
		brightNames = false
	}: {
		/** The study area; a buffer halo in it is left out. */
		area: FeatureCollection;
		/** Letter the basemap's names in the app's ink: its dark style's own is dim.
		 *  Off on a map that already letters them. */
		brightNames?: boolean;
	} = $props();

	const ID = 'study-area-ground';
	const INK = nameInk('dark');

	const mapContext = getMapContext();
	const darkBasemap = getContext<() => boolean>(DARK_BASEMAP);
	// Both: the theme flips before the style it brings, and a pick beats the theme.
	const on = $derived(themeStore.resolved === 'dark' && darkBasemap());

	function show(map: MlMap, data: FeatureCollection, names: boolean): () => void {
		/** Each name's own lettering, to give back. */
		const own: Record<string, (string | number | undefined)[]> = {};
		// At every change of the style: another basemap comes without any of this.
		const draw = () => {
			// Not `getStyle`, which serializes the whole style at every change of it.
			const order = map.getLayersOrder();
			const background = order.indexOf('background');
			// No basemap, or not yet.
			if (background < 0) return;
			if (!map.getLayer(ID)) {
				if (!map.getSource(ID)) map.addSource(ID, { type: 'geojson', data });
				map.addLayer(
					{
						id: ID,
						type: 'fill',
						source: ID,
						filter: AOI_REGION_FILTER,
						paint: { 'fill-color': STUDY_AREA_GROUND_DARK }
					},
					order[background + 1]
				);
			}
			if (!names) return;
			for (const id of order) {
				if (map.getLayer(id)?.type !== 'symbol') continue;
				if (map.getPaintProperty(id, NAME_PAINT[0]) === INK[0]) continue;
				own[id] = NAME_PAINT.map(
					(property) => map.getPaintProperty(id, property) as string | number | undefined
				);
				INK.forEach((value, i) => map.setPaintProperty(id, NAME_PAINT[i], value));
			}
		};
		draw();
		map.on('styledata', draw);
		return () => {
			map.off('styledata', draw);
			// The map itself is gone.
			if (!map.style) return;
			if (map.getLayer(ID)) map.removeLayer(ID);
			if (map.getSource(ID)) map.removeSource(ID);
			for (const [id, paint] of Object.entries(own))
				if (map.getLayer(id) && map.getPaintProperty(id, NAME_PAINT[0]) === INK[0])
					paint.forEach((value, i) => map.setPaintProperty(id, NAME_PAINT[i], value));
		};
	}

	$effect(() => {
		const map = mapContext.map;
		if (map && on) return show(map, area, brightNames);
	});
</script>
