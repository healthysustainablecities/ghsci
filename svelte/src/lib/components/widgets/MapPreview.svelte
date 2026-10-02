<script lang="ts">
	import {
		aoiBufferLinePaint,
		aoiRegionFillPaint,
		aoiRegionLinePaint
	} from '#lib/components/map/aoi.js';
	import { BASEMAP_CONFIG, defaultBasemapStyleFor } from '#lib/components/map/basemap.js';
	import { MapCamera } from '#lib/components/map/mapCamera.svelte.js';
	import { themeStore } from '#lib/stores/theme.svelte.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { RenderFailure } from '#lib/components/ui/render-failure/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import type * as GeoJSON from 'geojson';
	import type { GeoJSONSource, Map as MlMap, PaddingOptions } from 'maplibre-gl';
	import { onMount } from 'svelte';

	// AOI map preview: draws the project region on the shared basemap as the
	// canonical AOI depiction — the real boundary SOLID, the buffer halo DASHED —
	// using the same `aoi` spec as the Explore map, so the two are pixel-consistent.
	// Behaviour is prop-driven:
	//   - `loading`  → shows the overlay (e.g. while the preview is being fetched)
	//   - `animate`  → fly/ease to the bbox (default OFF: an instant fit)
	//   - `fit`      → padding / maxZoom / fly duration
	//   - `interactive` → allow or disable user gestures (default ON)
	//
	// Anti-flicker: an opaque curtain covers the map until it has fully SETTLED at
	// the region (MapLibre `idle` = camera done + basemap tiles loaded), then the
	// curtain fades out — so the world→region jump and the tile pop-in are never
	// seen. A re-fetch shows a lighter blur instead, keeping the map visible.
	let {
		map = $bindable(),
		regionGeometry = null,
		bufferGeometry = null,
		bbox = null,
		loading = false,
		animate = false,
		fit = {},
		interactive = true,
		attribution = 'default',
		attributionPosition = 'bottom-right',
		refit = true,
		class: className
	}: {
		/** The live MapLibre instance, for a sibling that needs to attach to it
		 *  (the region draw tool). Read-only in practice: this component owns the
		 *  lifecycle and nothing outside it should assign one. */
		map?: MlMap;
		regionGeometry?: GeoJSON.Geometry | null;
		bufferGeometry?: GeoJSON.Geometry | null;
		bbox?: [number, number, number, number] | null;
		loading?: boolean;
		animate?: boolean;
		// `padding` accepts MapLibre's PaddingOptions as well as a number, so a
		// caller can reserve a side — the dashboard hero frames the AOI clear of the
		// title overlaid across its lower third.
		fit?: { padding?: number | PaddingOptions; maxZoom?: number; duration?: number };
		interactive?: boolean;
		attribution?: 'default' | 'compact' | 'hidden';
		/** Where the compact credit sits. The dashboard hero scrims its lower half,
		 *  so a bottom-corner icon floats on flat background with nothing to credit;
		 *  it goes top-left, on the map itself. */
		attributionPosition?: 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right';
		/** Frame the camera on a new bbox. Turn it OFF for a boundary the user just
		 *  drew: they are looking at the shape they made, and re-fitting would pull
		 *  the view out from under the cursor the moment they finish. */
		refit?: boolean;
		class?: string;
	} = $props();

	let container: HTMLDivElement;
	let ready = $state(false);
	// Bumped on every `style.load`. A basemap swap wipes the style's sources and
	// layers, so the AOI effect below depends on this to re-add its own after one.
	let styleEpoch = $state(0);
	// The basemap URL currently applied, so the theme effect can tell a real change
	// from its own first run.
	let appliedStyle: string | undefined;
	// One-shot framing + reveal-on-settle, shared with the declarative map shells.
	const camera = new MapCamera();

	// Set when the map cannot start: MapLibre 6 throws without WebGL2. The promise
	// below never reaches the boundary, so the curtain shows it with a retry.
	let initError = $state<unknown>(null);
	let instance: MlMap | undefined;
	let destroyed = false;

	function startMap(): void {
		initError = null;
		// MapLibre 6 runs its worker from a separate module; `svelte-maplibre-gl/vite`
		// points it at the bundled copy, so the CSP needs no blob: worker.
		Promise.all([import('maplibre-gl'), import('svelte-maplibre-gl/vite')])
			.then(([{ AttributionControl, Map }]) => {
				if (destroyed || !container) return;
				appliedStyle = defaultBasemapStyleFor(themeStore.resolved).url;
				const m = new Map({
					container,
					style: appliedStyle,
					center: BASEMAP_CONFIG.initialCenter,
					zoom: BASEMAP_CONFIG.initialZoom,
					interactive,
					attributionControl: attribution === 'default' ? undefined : false
				});
				if (attribution === 'compact') {
					m.addControl(new AttributionControl({ compact: true }), attributionPosition);
				}
				instance = m;
				map = m;
				// A basemap swap (theme change) tears the style down and rebuilds it,
				// taking our hand-added AOI sources and layers with it. This is the
				// signal to put them back — same contract ResultsMap works to.
				m.on('style.load', () => {
					styleEpoch += 1;
				});
				m.on('load', () => {
					ready = true;
					// `compact: true` renders the icon AND opens it, and MapLibre only
					// minimizes on a resize — so a preview that never resizes shows the full
					// credit line forever, which on the dashboard hero is a white bar across
					// the primary action. Collapse it to the ⓘ once; the credit is one click
					// away, which is exactly what compact attribution is for. Safe to do
					// once: `_updateCompact` re-adds `-show` only when the container is not
					// already `maplibregl-compact`, and by now it is.
					m.getContainer()
						.querySelector('.maplibregl-ctrl-attrib.maplibregl-compact')
						?.classList.remove('maplibregl-compact-show');
				});
			})
			.catch((error: unknown) => {
				if (!destroyed) initError = error;
			});
	}

	onMount(() => {
		startMap();
		return () => {
			destroyed = true;
			// Clear the binding BEFORE removing it: a sibling that still holds this
			// instance (the draw tool) would otherwise act on a destroyed map, and
			// sibling teardown order is not guaranteed.
			map = undefined;
			camera.dispose();
			instance?.remove();
		};
	});

	// Follow the app theme. The read comes before the guards so the dependency is
	// registered on the first (pre-ready) run; `appliedStyle` makes the initial
	// pass a no-op, since the map was constructed with that style already.
	$effect(() => {
		const url = defaultBasemapStyleFor(themeStore.resolved).url;
		if (!map || !ready || appliedStyle === url) return;
		appliedStyle = url;
		map.setStyle(url);
	});

	$effect(() => {
		// Re-runs after a style swap: the sources below no longer exist, so the
		// `getSource` branch falls through and re-adds them onto the new style.
		// `void` because a bare expression statement trips no-unused-expressions.
		void styleEpoch;
		if (!map || !ready) return;
		const fc = (g: GeoJSON.Geometry | null): GeoJSON.FeatureCollection => ({
			type: 'FeatureCollection',
			features: g ? [{ type: 'Feature', geometry: g, properties: {} }] : []
		});
		const regionData = fc(regionGeometry);
		const bufferData = fc(bufferGeometry);
		const rSrc = map.getSource('aoi-region');
		if (rSrc && 'setData' in rSrc) {
			(rSrc as GeoJSONSource).setData(regionData);
			(map.getSource('aoi-buffer') as GeoJSONSource).setData(bufferData);
		} else {
			map.addSource('aoi-region', { type: 'geojson', data: regionData });
			map.addSource('aoi-buffer', { type: 'geojson', data: bufferData });
			// Buffer (dashed) under the boundary; faint fill under the solid line.
			map.addLayer({
				id: 'aoi-buffer-line',
				type: 'line',
				source: 'aoi-buffer',
				paint: aoiBufferLinePaint(true, undefined, themeStore.resolved)
			});
			map.addLayer({
				id: 'aoi-region-fill',
				type: 'fill',
				source: 'aoi-region',
				paint: aoiRegionFillPaint()
			});
			map.addLayer({
				id: 'aoi-region-line',
				type: 'line',
				source: 'aoi-region',
				paint: aoiRegionLinePaint(true, undefined, themeStore.resolved)
			});
		}
		camera.sync(map, refit ? bbox : null, 'preview', {
			loading,
			fit: {
				padding: fit.padding ?? 40,
				maxZoom: fit.maxZoom ?? 12,
				// Default: jump instantly (no fly). Opt in to the animation.
				animate,
				duration: animate ? (fit.duration ?? 600) : 0
			}
		});
	});

	const curtainHidden = $derived(camera.revealed && !loading);
</script>

<!-- Imperative MapLibre setup is the throw-prone path; the boundary keeps a
     preview failure local to this widget, and reset() re-runs onMount, which
     rebuilds the map from scratch. -->
<svelte:boundary onerror={(e) => console.error('map preview failed to render', e)}>
	<div class={cn('relative h-full min-h-[420px] w-full', className)}>
		<div
			bind:this={container}
			class="border-border h-full w-full overflow-hidden rounded-lg border"
		></div>

		<!-- Curtain: opaque until the first region render settles; a light blur on
	     re-fetch; faded out (and click-through) once settled. -->
		<div
			class={cn(
				'absolute inset-0 flex items-center justify-center rounded-lg border transition-all duration-500',
				curtainHidden ? 'opacity-0' : 'opacity-100',
				// Click-through as soon as the map beneath is real: only the FIRST
				// paint's opaque curtain should block, and a refetch veil that eats
				// the opening click of a drawing is indistinguishable from a dead map.
				camera.revealed && 'pointer-events-none',
				camera.revealed && loading ? 'bg-background/50 backdrop-blur-sm' : 'bg-card'
			)}
			role="status"
			aria-live="polite"
			aria-hidden={curtainHidden}
			data-testid="map-curtain"
			data-revealed={curtainHidden}
		>
			{#if initError}
				<RenderFailure title={m.boundary_map_preview_failed()} error={initError} reset={startMap} />
			{:else if loading || !camera.revealed}
				<span class="text-muted-foreground flex items-center gap-2 text-sm font-medium">
					<Spinner class="size-4" aria-hidden="true" />
					Loading…
				</span>
			{/if}
		</div>
	</div>
	{#snippet failed(error, reset)}
		<RenderFailure title={m.boundary_map_preview_failed()} {error} {reset} />
	{/snippet}
</svelte:boundary>
