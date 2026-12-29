<script lang="ts">
	// In the dark theme, a neutral grey ground under the data, on the study area:
	// over the basemap's land and water, under its roads and names and everything the
	// app draws. Without it the dark end of a scale sinks into the dark basemap, and a
	// square with no value is drawn on nothing. Mounted inside a map (`BaseMap`).
	import type { FeatureCollection } from 'geojson';
	import type { Map as MlMap } from 'maplibre-gl';
	import { getMapContext } from 'svelte-maplibre-gl';
	import { STUDY_AREA_GROUND_DARK } from '#lib/colours/index.js';
	import { AOI_REGION_FILTER } from '#lib/components/map/aoi.js';
	import { MAP_INK } from '#lib/components/project/home/profile.js';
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
	/** What a basemap draws over its land and water. */
	const OVER_GROUND = ['building', 'aeroway', 'transportation', 'boundary'];
	const LETTERING = ['text-color', 'text-halo-color', 'text-halo-width'] as const;
	const INK = [MAP_INK.dark.pin, MAP_INK.dark.pinHalo, 1.5];

	const mapContext = getMapContext();

	function show(map: MlMap, data: FeatureCollection, names: boolean): () => void {
		/** Each name's own lettering, to give back. */
		const own: Record<string, (string | number | undefined)[]> = {};
		// At every change of the style: another basemap comes without any of this.
		const draw = () => {
			// Undefined until the style is in.
			const layers = map.getStyle()?.layers ?? [];
			const before = layers.find(
				(layer) =>
					layer.type === 'symbol' ||
					((layer.type === 'fill' || layer.type === 'line') &&
						OVER_GROUND.includes(layer['source-layer'] ?? ''))
			);
			if (!before) return;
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
					before.id
				);
			}
			if (!names) return;
			for (const { id, type } of layers) {
				if (type !== 'symbol' || map.getPaintProperty(id, LETTERING[0]) === INK[0]) continue;
				own[id] = LETTERING.map(
					(property) => map.getPaintProperty(id, property) as string | number | undefined
				);
				INK.forEach((value, i) => map.setPaintProperty(id, LETTERING[i], value));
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
				if (map.getLayer(id) && map.getPaintProperty(id, LETTERING[0]) === INK[0])
					paint.forEach((value, i) => map.setPaintProperty(id, LETTERING[i], value));
		};
	}

	$effect(() => {
		const map = mapContext.map;
		if (map && themeStore.resolved === 'dark') return show(map, area, brightNames);
	});
</script>
