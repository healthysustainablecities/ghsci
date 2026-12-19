<script lang="ts">
	import type { Map as MlMap } from 'maplibre-gl';
	import { PenLine, Square, X } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { RegionInput } from '#lib/api/queries.js';
	import { DEFAULT_REGION_BUFFER_M } from '#lib/stores/project/defaults.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		map,
		bufferM = DEFAULT_REGION_BUFFER_M,
		drawing = $bindable(false),
		ondrawn
	}: {
		map?: MlMap;
		/** Carried onto whatever is drawn, so drawing never silently resets it. */
		bufferM?: number;
		/** Whether a draw tool is armed, for the map to turn its View switch off. */
		drawing?: boolean;
		ondrawn: (region: RegionInput) => void;
	} = $props();

	type Mode = 'rectangle' | 'polygon';

	let mode = $state<Mode | null>(null);
	$effect(() => {
		drawing = mode !== null;
	});
	let announcement = $state('');
	// Bumped when the basemap style is torn down and rebuilt (a theme flip), which
	// takes every hand-added source and layer with it — terra-draw's included. The
	// adapter registers no `style.load` listener of its own, so without this an
	// active drawing silently stops rendering and the tool looks dead.
	let styleEpoch = $state(0);

	$effect(() => {
		const target = map;
		if (!target) return;
		const bump = () => (styleEpoch += 1);
		target.on('style.load', bump);
		return () => target.off('style.load', bump);
	});

	// terra-draw loads on FIRST activation, not at import: it is a drawing engine
	// that most visits to this tab never touch, and MapPreview already sets the
	// precedent of deferring maplibre itself.
	$effect(() => {
		const active = mode;
		const target = map;
		void styleEpoch;
		if (!target || !active) return;

		let instance: { stop: () => void } | null = null;
		let cancelled = false;

		const attach = async () => {
			const [
				{ TerraDraw, TerraDrawRectangleMode, TerraDrawPolygonMode },
				{ TerraDrawMapLibreGLAdapter }
			] = await Promise.all([import('terra-draw'), import('terra-draw-maplibre-gl-adapter')]);
			// Checked AFTER the await as well as before: the effect can be torn down
			// while the dynamic import is in flight, and a `start()` that lands after
			// its own teardown leaves a live engine on the map with no handle to stop.
			if (cancelled) return;

			// `{ map }` only. The upstream getting-started guide shows a `lib` field
			// beside it — that is the Mapbox adapter's shape; this one's types take
			// the map and nothing else.
			const draw = new TerraDraw({
				adapter: new TerraDrawMapLibreGLAdapter({ map: target }),
				modes: [new TerraDrawRectangleMode(), new TerraDrawPolygonMode()]
			});

			draw.on('finish', (id: string | number) => {
				const feature = draw.getSnapshotFeature(id);
				const geometry = feature?.geometry;
				if (!geometry || geometry.type !== 'Polygon') return;
				announcement = m.region_draw_done();
				mode = null;
				ondrawn(regionFrom(geometry as GeoJSON.Polygon, active));
			});

			draw.start();
			draw.setMode(active);
			instance = draw;
			if (cancelled) draw.stop();
		};

		void attach().catch(() => {
			// The engine could not attach (a style torn down mid-import is the likely
			// cause). Drop out of draw mode rather than leaving a pressed button over
			// a map that will not draw.
			if (!cancelled) mode = null;
		});

		return () => {
			cancelled = true;
			try {
				instance?.stop();
			} catch {
				// The map can be removed before this component's teardown runs —
				// sibling destroy order is not guaranteed — and stopping against a
				// destroyed map throws. Nothing is left to clean up in that case.
			}
		};
	});

	/** A rectangle IS a bbox, and saying so keeps the backend's ordered-lon/lat
	 *  validator and a config a human can read; a freehand outline has no such
	 *  shorthand and stays GeoJSON. */
	function regionFrom(geometry: GeoJSON.Polygon, drawn: Mode): RegionInput {
		if (drawn === 'rectangle') {
			const ring = geometry.coordinates[0] ?? [];
			const lons = ring.map((c) => c[0]);
			const lats = ring.map((c) => c[1]);
			return {
				kind: 'bounds',
				bbox: [Math.min(...lons), Math.min(...lats), Math.max(...lons), Math.max(...lats)],
				buffer_m: bufferM
			};
		}
		return { kind: 'geojson', geojson: geometry, buffer_m: bufferM };
	}

	function toggle(next: Mode): void {
		mode = mode === next ? null : next;
		announcement =
			mode === null
				? ''
				: next === 'rectangle'
					? m.region_draw_hint_rectangle()
					: m.region_draw_hint_polygon();
	}

	function cancel(): void {
		mode = null;
		announcement = '';
	}
</script>

<div
	class="border-border bg-popover/95 absolute top-3 right-3 z-10 flex flex-col gap-1 rounded-lg border p-1 shadow-lg backdrop-blur"
>
	<Button
		type="button"
		variant={mode === 'rectangle' ? 'secondary' : 'ghost'}
		size="icon-sm"
		aria-pressed={mode === 'rectangle'}
		aria-label={m.region_draw_rectangle()}
		title={m.region_draw_rectangle()}
		disabled={!map}
		onclick={() => toggle('rectangle')}
	>
		<Square class="size-4" />
	</Button>
	<Button
		type="button"
		variant={mode === 'polygon' ? 'secondary' : 'ghost'}
		size="icon-sm"
		aria-pressed={mode === 'polygon'}
		aria-label={m.region_draw_polygon()}
		title={m.region_draw_polygon()}
		disabled={!map}
		onclick={() => toggle('polygon')}
	>
		<PenLine class="size-4" />
	</Button>
	{#if mode}
		<Button
			type="button"
			variant="ghost"
			size="icon-sm"
			aria-label={m.region_draw_cancel()}
			title={m.region_draw_cancel()}
			onclick={cancel}
		>
			<X class="size-4" />
		</Button>
	{/if}
</div>

{#if mode}
	<!-- aria-hidden: the sr-only live region below carries the same sentence, and
		 announcing it twice is worse than not showing it. -->
	<p
		aria-hidden="true"
		class="bg-popover/95 text-muted-foreground absolute top-3 left-1/2 z-10 -translate-x-1/2 rounded-md border px-2 py-1 text-xs backdrop-blur"
	>
		{announcement}
	</p>
{/if}

<!-- Drawing is a pointer gesture with no keyboard equivalent; the Coordinates
	 panel is that path. This at least tells a screen-reader user what the tool is
	 doing and when it finished. -->
<p class="sr-only" role="status" aria-live="polite">{announcement}</p>
