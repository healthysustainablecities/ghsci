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
	import { ColorReliefLayer, getMapContext, RasterDEMTileSource } from 'svelte-maplibre-gl';
	import { untrack } from 'svelte';
	import type { SvelteMap } from 'svelte/reactivity';

	import { useRasterTileJson } from '#lib/api/layers.js';
	import type { ChoroplethScale } from '#lib/choropleth/index.js';
	import type { HoverLayer } from '#lib/components/map/featureHover.svelte.js';
	import type { TooltipDescriptor } from '#lib/components/map/tooltip.js';
	import { rasterHit } from '#lib/map/rasterHover.js';
	import { whenSourceReady } from '#lib/map/sourceReady.js';
	import { classRunStops, codeOf } from '#lib/map/valueRaster.js';

	let {
		url,
		scale,
		transparentBelow = null,
		opacity = 1,
		hoverSlot,
		beforeId,
		visible = true,
		tooltip,
		hover,
		readPoints,
		onReady
	}: {
		/** The raster's TileJSON. */
		url: string;
		/** Null until it is known: nothing is painted. */
		scale: ChoroplethScale | null;
		/** Values below this are not painted. */
		transparentBelow?: number | null;
		opacity?: number;
		/** What it shows, whichever its file (`HoverLayer.slot`). */
		hoverSlot: string;
		beforeId?: string;
		/** Off hides the layer, which keeps its source and takes no hover. */
		visible?: boolean;
		/** The hovered cell's card; its value is the field `v`. */
		tooltip?: TooltipDescriptor;
		/** The map's hover registrations, which this layer joins while it shows. */
		hover?: SvelteMap<string, HoverLayer>;
		/** Warm the cells under the pointer and pin before promoting a new grid. */
		readPoints?: [number, number][];
		/** Its tiles in view are in, or none will come: it can be shown. */
		onReady?: (url: string) => void;
	} = $props();

	// The TileJSON is read here, not given to MapLibre as the source's `url`: its
	// facts colour and hover the layer, and its `tiles` are root-relative, which
	// MapLibre does not resolve. The tile template is made absolute as MvtLayer's
	// is, and `new URL` would escape its braces.
	const tileJson = useRasterTileJson(() => url);
	const tj = $derived(tileJson.data);
	const id = $derived(`value-raster:${url}`);

	const mapContext = getMapContext();
	$effect(() => {
		const map = mapContext.map;
		const shown = url;
		if (!onReady) return;
		if (!visible) onReady(shown);
		else if (tileJson.failed) onReady(shown);
		else if (map && tj && scale) {
			const facts = tj;
			const points = readPoints;
			let active = true;
			const announce = () => {
				if (!active) return;
				for (const point of points ?? []) {
					const hit = rasterHit(facts, point, announce);
					if (hit === undefined) return;
					if (hit && 'retryAt' in hit) return;
				}
				onReady?.(shown);
			};
			const cancel = whenSourceReady(map, id, announce);
			return () => {
				active = false;
				cancel();
			};
		}
	});

	// The first raster on a map takes over from none: it fades in whole, once its tiles
	// are there, and not square by square. One loaded unseen, behind another, has them.
	const FADE_MS = 300;
	const ARRIVE_LIMIT_MS = 1_500;
	const first = untrack(() => opacity > 0);
	// Promotion changes layer opacity and DOM in one Svelte flush. Draw once
	// after the layer updates, before the browser composites the new legend.
	let promoted = first;
	$effect(() => {
		if (promoted || !visible || opacity <= 0 || !mapContext.map) return;
		promoted = true;
		queueMicrotask(() => mapContext.map?.redraw());
	});
	let arrived = $state(!first);
	let fading = $state(first);
	$effect(() => {
		const map = mapContext.map;
		if (arrived || !map || !tj || !scale) return;
		const arrive = () => (arrived = true);
		const cancel = whenSourceReady(map, id, arrive);
		// Tiles that hang never hold back the ones that came.
		const limit = setTimeout(arrive, ARRIVE_LIMIT_MS);
		return () => {
			cancel();
			clearTimeout(limit);
		};
	});
	$effect(() => {
		if (!arrived || !fading) return;
		const done = setTimeout(() => (fading = false), FADE_MS + 100);
		return () => clearTimeout(done);
	});

	// Registered as soon as it is to be shown, so nothing under it is read in its
	// place while its TileJSON is fetched: until then its answer is not ready. A cell
	// left transparent has no value to report: the card never disagrees with the colour
	// under the pointer.
	$effect(() => {
		const facts = tj;
		const layerId = `${id}:relief`;
		// The map it joins, kept: the prop can be gone by the time this leaves (the
		// update that takes a raster off the map also takes its hover), and a cleanup
		// that throws leaves the map's raster list dead.
		const joined = hover;
		if (!joined || !tooltip || !visible || tileJson.failed || (facts && !scale)) return;
		const floor = facts && transparentBelow != null ? codeOf(transparentBelow, facts) : 1;
		joined.set(layerId, {
			tooltip,
			slot: hoverSlot,
			beforeId,
			at: (lngLat, wake) => {
				if (!facts) return undefined;
				const hit = rasterHit(facts, lngLat, wake);
				if (!hit || 'retryAt' in hit) return hit;
				if (hit.code < floor) return null;
				return {
					id: hit.row * facts.width + hit.col,
					properties: { v: hit.value },
					outline: hit.ring
				};
			}
		});
		return () => joined.delete(layerId);
	});
</script>

{#key url}
	{#if tj && scale}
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
					'color-relief-opacity': arrived ? opacity : 0,
					// At once from then on: a raster takes over from another in one frame.
					'color-relief-opacity-transition': { duration: fading ? FADE_MS : 0 },
					resampling: 'nearest'
				}}
			/>
		</RasterDEMTileSource>
	{/if}
{/key}
