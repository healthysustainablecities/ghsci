<script lang="ts">
	// In the dark theme on the dark basemap, the basemap's names in the app's ink: the
	// style's own lettering is too dim to read on the data. Mounted inside a map
	// (`BaseMap`).
	import type { Map as MlMap } from 'maplibre-gl';
	import { getContext } from 'svelte';
	import { getMapContext } from 'svelte-maplibre-gl';
	import { DARK_BASEMAP, NAME_PAINT, nameInk } from '#lib/components/map/basemap.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';

	const INK = nameInk('dark');

	const mapContext = getMapContext();
	const darkBasemap = getContext<() => boolean>(DARK_BASEMAP);
	// Both: the theme flips before the style it brings, and a pick beats the theme.
	const on = $derived(themeStore.resolved === 'dark' && darkBasemap());

	function show(map: MlMap): () => void {
		/** Each name's own lettering, to give back. */
		const own: Record<string, (string | number | undefined)[]> = {};
		// At every change of the style: another basemap comes without any of this.
		const draw = () => {
			// Not `getStyle`, which serializes the whole style at every change of it.
			for (const id of map.getLayersOrder()) {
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
			for (const [id, paint] of Object.entries(own))
				if (map.getLayer(id) && map.getPaintProperty(id, NAME_PAINT[0]) === INK[0])
					paint.forEach((value, i) => map.setPaintProperty(id, NAME_PAINT[i], value));
		};
	}

	$effect(() => {
		const map = mapContext.map;
		if (map && on) return show(map);
	});
</script>
