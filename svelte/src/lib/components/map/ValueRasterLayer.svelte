<script lang="ts">
	// One value raster (ADR 0027): the API serves its lattice as 24-bit integer
	// codes in PNG tiles; MapLibre decodes them as `raster-dem` with custom encoding
	// and colours them with `color-relief` class runs, so a recolour is a paint
	// change and never a request. Grid indicators, Population and the satellite
	// composites all draw through this one component.
	//
	// Keyed by the TileJSON URL, which names the raster file: a rerun is another
	// file, so another key re-creates the source and the layer, and old tiles are
	// never painted under new stops.
	//
	// Hover: MapLibre cannot hit-test a raster, so the layer registers itself in
	// `hover` as a placed layer (`HoverLayer.at`), read by `MapHover` with every
	// other layer: the cell under the pointer, its value as `v` on `tooltip`.
	import { useQueryClient } from '@tanstack/svelte-query';
	import { ColorReliefLayer, RasterDEMTileSource } from 'svelte-maplibre-gl';
	import type { SvelteMap } from 'svelte/reactivity';

	import { rasterTileJsonQuery } from '#lib/api/layers.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import type { ChoroplethScale } from '#lib/choropleth/index.js';
	import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
	import type { TooltipDescriptor } from '#lib/components/map/tooltip.js';
	import { rasterHit } from '#lib/map/rasterHover.js';
	import { classRunStops, codeOf, type RasterTileJson } from '#lib/map/valueRaster.js';

	let {
		url,
		scale,
		transparentBelow = null,
		opacity = 1,
		beforeId,
		visible = true,
		tooltip,
		hover
	}: {
		/** The raster's TileJSON. */
		url: string;
		scale: ChoroplethScale;
		/** Values below this are not painted. */
		transparentBelow?: number | null;
		opacity?: number;
		beforeId?: string;
		/** Off hides the layer, which keeps its source and takes no hover. */
		visible?: boolean;
		/** The hovered cell's card; its value is the field `v`. */
		tooltip?: TooltipDescriptor;
		/** The map's hover registrations, which this layer joins while it shows. */
		hover?: SvelteMap<string, HoverLayer>;
	} = $props();

	// The TileJSON is read here, not given to MapLibre as the source's `url`: its
	// facts colour and hover the layer, and its `tiles` are root-relative, which
	// MapLibre does not resolve. The tile template is made absolute as MvtLayer's
	// is, and `new URL` would escape its braces.
	const query = rasterTileJsonQuery(() => url);
	// This URL's facts, read from the cache when the query settles. `query.data`
	// is handed over a task after the URL changes, so it is still the last raster's
	// for a moment: a source mounted then would pair this URL with that raster (and
	// the new scale with its tiles), and read its facts gone by the time it is added.
	const queryClient = useQueryClient();
	const tj = $derived.by(() => {
		void query.data;
		return queryClient.getQueryData<RasterTileJson>(queryKeys.rasterTileJson(url));
	});
	const id = $derived(`value-raster:${url}`);

	// A cell left transparent has no value to report: the card never disagrees
	// with the colour under the pointer.
	$effect(() => {
		const facts = tj;
		const layerId = `${id}:relief`;
		if (!hover || !tooltip || !facts || !visible) return;
		const floor = transparentBelow == null ? 1 : codeOf(transparentBelow, facts);
		hover.set(layerId, {
			tooltip,
			at: (lngLat, wake) => {
				const hit = rasterHit(facts, lngLat, wake);
				if (!hit || hit.code < floor) return null;
				return {
					id: hit.row * facts.width + hit.col,
					properties: { v: hit.value },
					outline: hit.ring
				};
			}
		});
		return () => hover.delete(layerId);
	});
</script>

{#key url}
	{#if tj}
		<RasterDEMTileSource
			{id}
			tiles={tj.tiles.map((tile) => window.location.origin + tile)}
			minzoom={tj.minzoom}
			maxzoom={tj.maxzoom}
			bounds={tj.bounds}
			tileSize={tj.tileSize}
			encoding="custom"
			redFactor={65536}
			greenFactor={256}
			blueFactor={1}
			baseShift={0}
		>
			<ColorReliefLayer
				id={`${id}:relief`}
				{beforeId}
				layout={{ visibility: visible ? 'visible' : 'none' }}
				paint={{
					'color-relief-color': classRunStops(scale, tj, transparentBelow),
					'color-relief-opacity': opacity,
					resampling: 'nearest'
				}}
			/>
		</RasterDEMTileSource>
	{/if}
{/key}
