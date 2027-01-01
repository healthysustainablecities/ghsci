<script lang="ts">
	// ProfileMap's MapLibre side, loaded on demand: the rasters in crisp squares under
	// the study-area line, the basemap's names over them, and the pin on top. The
	// controls are the ones of every map in the app (`BaseMap`, here the shared `StagedMap`).
	import type { Geometry } from 'geojson';
	import type { Map as MlMap, PaddingOptions } from 'maplibre-gl';
	import { untrack } from 'svelte';
	import { CircleLayer, GeoJSONSource, LineLayer } from 'svelte-maplibre-gl';
	import { SvelteSet } from 'svelte/reactivity';
	import { mapRasters } from '#lib/choropleth/index.js';
	import { featureCollectionBounds } from '#lib/components/map/bounds.js';
	import { MAP_INK, NAME_PAINT, nameInk } from '#lib/components/map/basemap.js';
	import { fitMapToBbox } from '#lib/components/map/mapCamera.js';
	import { MAP_DEFAULTS } from '#lib/components/map/mapDefaults.js';
	import StagedMap from '#lib/components/map/StagedMap.svelte';
	import ValueRasterLayer from '#lib/components/map/ValueRasterLayer.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import type { MapFrame } from './profileMap.js';

	let {
		projectId,
		region,
		frame,
		waiting,
		next,
		pin,
		credits,
		padding,
		answered,
		wide,
		name,
		onShown
	}: {
		projectId: string;
		region: Geometry;
		/** Null: no raster to draw. */
		frame: MapFrame | null;
		/** The measure chosen has a raster to come: the one shown stays until then. */
		waiting: boolean;
		/** That measure's name. */
		next: string;
		pin: { lon: number; lat: number } | null;
		credits: string[];
		padding: PaddingOptions;
		/** An answer of the address search takes some of that room. */
		answered: boolean;
		wide: boolean;
		/** The city's: the map's name while it shows no measure. */
		name: string;
		/** Told what the map has in view, each time that changes. */
		onShown: (frame: MapFrame | null) => void;
	} = $props();

	/** Under the line in the other ink, so that it shows on any basemap. */
	const CASING = 'profile-region:casing';
	const OUTLINE = 'profile-region:line';
	const PIN = 'profile-pin:circle';
	/** Streets and their names: some 600 m around the pin. */
	const PIN_ZOOM = 14.5;
	/** At that zoom the streets show through the squares. */
	const PIN_OPACITY = 0.6;
	const STREET_ZOOM = 13;
	/** A raster whose tiles hang is shown all the same, after this long. */
	const LOAD_LIMIT_MS = 10_000;

	let map = $state<MlMap | undefined>();
	const ink = $derived(MAP_INK[themeStore.resolved]);
	const collection = (geometry: Geometry) => ({
		type: 'FeatureCollection' as const,
		features: [{ type: 'Feature' as const, geometry, properties: {} }]
	});
	const outline = $derived(collection(region));
	const bounds = $derived(featureCollectionBounds(outline));

	// --- the rasters: the next frame loads unseen, and takes over at once ---------------
	const urlsOf = (of: MapFrame | null) =>
		of ? [of.none, of.value].filter((url) => url !== null) : [];
	const same = (a: MapFrame | null, b: MapFrame | null) =>
		a?.none === b?.none && a?.value === b?.value;
	let shown = $state.raw<MapFrame | null>(null);
	const loaded = new SvelteSet<string>();
	$effect.pre(() => {
		if (waiting) return;
		const next = frame;
		const arrived = urlsOf(next).every((url) => loaded.has(url));
		untrack(() => {
			if (next && shown && !same(next, shown) && !arrived) return;
			if (!same(next, shown)) loaded.clear();
			shown = next;
			onShown(next);
		});
	});
	// What was loaded of a frame dies with it, when another is chosen before it is in.
	const loading = $derived(waiting || same(frame, shown) ? '' : urlsOf(frame).join());
	$effect.pre(() => {
		const urls = loading ? loading.split(',') : [];
		loaded.clear();
		const limit = setTimeout(() => urls.forEach((url) => loaded.add(url)), LOAD_LIMIT_MS);
		return () => clearTimeout(limit);
	});
	const layers = $derived(
		[shown, waiting || same(frame, shown) ? null : frame].flatMap((of) =>
			of
				? mapRasters(of.value, of.none, of.scale).map((raster) => ({
						...raster,
						visible: of === shown
					}))
				: []
		)
	);

	// --- the camera ---------------------------------------------------------------------
	/** The pin, where the map has something to show around it: not of an address
	 *  outside the study area. */
	const target = $derived(
		pin &&
			bounds &&
			pin.lon >= bounds[0] &&
			pin.lat >= bounds[1] &&
			pin.lon <= bounds[2] &&
			pin.lat <= bounds[3]
			? pin
			: null
	);
	/** The map is at the pin, not at the whole study area. */
	let near = $state(false);
	let atStreets = $state(false);
	const opacity = $derived(near && atStreets ? PIN_OPACITY : MAP_DEFAULTS.surfaceOpacity);
	/** The reader moved the map since it was last framed: a resize leaves it there. */
	let moved = false;
	/** The whole area was last framed in the room an answer left. */
	let beside = false;
	function frameMap(on: MlMap, animate: boolean): void {
		moved = false;
		beside = answered && !near;
		if (near && target) {
			const { lon, lat } = target;
			// Not a fit: its padding misplaces a point on a tilted map. An offset is exact.
			const { left = 0, right = 0, top = 0, bottom = 0 } = padding;
			on.easeTo({
				center: [lon, lat],
				zoom: PIN_ZOOM,
				offset: [(left - right) / 2, (top - bottom) / 2],
				animate
			});
		} else fitMapToBbox(on, bounds, { padding, animate });
	}
	// A map comes framed by `BaseMap`, beside the answer that was there before it.
	$effect(() => {
		if (map) beside = untrack(() => answered);
	});
	// To an address when it is found, and back when it is cleared.
	$effect(() => {
		if (!map) return;
		const on = map;
		const at = target;
		untrack(() => {
			if (!at && !near) return;
			near = at !== null;
			frameMap(on, true);
		});
	});
	/** By value: the same room said again is no reason to move. */
	const room = $derived(JSON.stringify(padding));
	// The room around the pin changed, as when a card opens over the map: to its middle,
	// unless the reader has the map elsewhere by now.
	$effect(() => {
		void room;
		const on = map;
		untrack(() => {
			if (on && near && !moved) frameMap(on, true);
		});
	});
	// The answer went: the whole area takes its room back. Framed at rest, it never moved.
	$effect(() => {
		if (!map || answered) return;
		const on = map;
		untrack(() => {
			if (beside && !moved) frameMap(on, true);
		});
	});
	$effect(() => {
		if (!map) return;
		const on = map;
		const onMove = (event: { originalEvent?: unknown }) => {
			if (event.originalEvent) moved = true;
		};
		// MapLibre also says so of a map that kept its size: it is not framed again.
		const size = () => `${on.getContainer().clientWidth}x${on.getContainer().clientHeight}`;
		let was = size();
		const onResize = () => {
			if (size() === was) return;
			was = size();
			if (!moved) frameMap(on, false);
		};
		on.on('movestart', onMove);
		const onZoom = () => (atStreets = on.getZoom() >= STREET_ZOOM);
		on.on('resize', onResize);
		on.on('zoomend', onZoom);
		return () => {
			on.off('movestart', onMove);
			on.off('resize', onResize);
			on.off('zoomend', onZoom);
		};
	});
	// The canvas is the map a reader moves: it says what the map shows.
	// Other pages have the map after this one: it leaves with the name it came with.
	$effect(() => {
		const canvas = map?.getCanvas();
		const given = canvas?.getAttribute('aria-label');
		return () => canvas?.setAttribute('aria-label', given ?? '');
	});
	$effect(() => map?.getCanvas().setAttribute('aria-label', shown?.label ?? name));

	// The squares over the basemap, and its names over the squares. At every change of the
	// style: another basemap can come in with its roads over the map's own layers. The
	// names go back under and to their own colours when the map goes on to another page.
	$effect(() => {
		if (!map) return;
		const on = map;
		const lettering = nameInk(themeStore.resolved);
		const typeOf = (id: string) => on.getLayer(id)?.type;
		/** The names moved: the basemap layer each was under, and its own lettering. */
		let names: { id: string; under?: string; paint: (string | number | undefined)[] }[] = [];
		const arrange = () => {
			const own = on
				.getLayersOrder()
				.filter((id) => id.startsWith('value-raster:') || id === CASING || id === OUTLINE);
			const raised = on.getLayersOrder().filter((id) => typeOf(id) === 'fill-extrusion');
			const ground = on
				.getLayersOrder()
				.findLastIndex((id) => ![...own, ...raised, PIN].includes(id) && typeOf(id) !== 'symbol');
			if (own.length && on.getLayersOrder().indexOf(own[0]) < ground)
				for (const id of [...own, ...raised]) on.moveLayer(id, on.getLayer(PIN) ? PIN : undefined);
			const order = on.getLayersOrder();
			const base = order.filter((id) => ![...own, ...raised, PIN].includes(id));
			// Moving a layer changes the style again: none left under the line ends it.
			for (const id of order.slice(0, Math.max(order.indexOf(OUTLINE), 0))) {
				if (typeOf(id) !== 'symbol') continue;
				names = names.filter((one) => one.id !== id);
				names.push({
					id,
					under: base[base.indexOf(id) + 1],
					paint: NAME_PAINT.map(
						(property) => on.getPaintProperty(id, property) as string | number | undefined
					)
				});
				on.moveLayer(id, on.getLayer(PIN) ? PIN : undefined);
				// The dark basemap's own lettering is too dim to read on the colours.
				lettering.forEach((value, i) => on.setPaintProperty(id, NAME_PAINT[i], value));
			}
		};
		arrange();
		on.on('styledata', arrange);
		return () => {
			on.off('styledata', arrange);
			if (!on.style) return;
			// The last first: each goes under one that is already back.
			for (const { id, under, paint } of names.reverse()) {
				// Another basemap can have a layer of the same name, which is as it should be.
				if (!on.getLayer(id) || on.getPaintProperty(id, NAME_PAINT[0]) !== lettering[0]) continue;
				on.moveLayer(id, under && on.getLayer(under) ? under : undefined);
				paint.forEach((value, i) => on.setPaintProperty(id, NAME_PAINT[i], value));
			}
		};
	});
</script>

<StagedMap
	place={projectId}
	bind:map
	contentBounds={bounds}
	autoFit
	autoFitOptions={{ padding }}
	fitOptions={{ padding }}
	fitKey="profile"
	{credits}
	waiting={waiting || !same(frame, shown) ? m.loading_named({ name: next }) : null}
	showFitControl
	onFit={() => {
		near = false;
		moved = false;
		beside = answered;
	}}
	showStyleControl
	showNavigationControl={wide}
	controlsSide={wide ? 'left' : 'right'}
	controlsTop={answered && !wide ? padding.top : null}
	attributionPosition={wide ? 'bottom-left' : 'bottom-right'}
	reveal
	class="absolute inset-0"
>
	<GeoJSONSource id="profile-region" data={outline}>
		<LineLayer id={CASING} paint={{ 'line-color': ink.pinHalo, 'line-width': 3.5 }} />
		<LineLayer id={OUTLINE} paint={{ 'line-color': ink.outline, 'line-width': 1.5 }} />
	</GeoJSONSource>
	{#each layers as layer (layer.url)}
		<ValueRasterLayer
			url={layer.url}
			scale={layer.scale}
			opacity={layer.visible ? opacity : 0}
			hoverSlot={layer.slot}
			beforeId={CASING}
			onReady={layer.visible ? undefined : (url) => loaded.add(url)}
		/>
	{/each}
	{#if pin}
		<GeoJSONSource
			id="profile-pin"
			data={collection({ type: 'Point', coordinates: [pin.lon, pin.lat] })}
		>
			<CircleLayer
				id={PIN}
				paint={{
					'circle-radius': 6,
					'circle-color': ink.pin,
					'circle-stroke-color': ink.pinHalo,
					'circle-stroke-width': 3
				}}
			/>
		</GeoJSONSource>
	{/if}
</StagedMap>
