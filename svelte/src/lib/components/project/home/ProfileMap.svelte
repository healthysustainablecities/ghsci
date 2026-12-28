<script lang="ts">
	// The profile's one map: the raster of the measure chosen, in the squares it was
	// computed in, over the study area, with its legend. MapLibre loads only once it is
	// on the page. A raster that is not to be had is a line of text in the legend's place.
	import type { Geometry } from 'geojson';
	import type { PaddingOptions } from 'maplibre-gl';
	import { useRasterTileJson } from '#lib/api/layers.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import ClassLegend from './ClassLegend.svelte';
	import type { MapFrame, MapRaster } from './profileMap.js';
	import { classesOf, type MeasureMap } from './topics.js';

	let {
		projectId,
		name,
		region,
		measure,
		measureName = '',
		raster,
		pin = null,
		credits = [],
		padding,
		wide = true
	}: {
		projectId: string;
		/** The city's. */
		name: string;
		/** The study area: framed, and drawn as a line. */
		region: Geometry;
		/** Null: nothing is measured, and the map shows the study area alone. */
		measure: MeasureMap | null;
		/** What its card calls it, said while its raster loads. */
		measureName?: string;
		raster: MapRaster;
		pin?: { lon: number; lat: number } | null;
		/** The credits of the project's data, as HTML. */
		credits?: string[];
		/** Room kept free around the study area, for what stands over the map. */
		padding: PaddingOptions;
		/** The profile's card is beside the legend, not under the map. */
		wide?: boolean;
	} = $props();

	// A city where no point reached the destination has only its no-result squares.
	// One kept from an earlier visit waits for the server to say it still stands.
	const drawn = $derived(
		measure && raster.state !== 'pending' ? (raster.url ?? raster.none) : null
	);
	const tileJson = useRasterTileJson(() => drawn);
	const classes = $derived(
		measure && classesOf(measure, tileJson.data?.percentiles, raster.horizon)
	);
	const missing = $derived(
		raster.state === 'busy'
			? m.profile_map_busy()
			: (raster.state === 'ready' && !drawn) || tileJson.failed
				? m.profile_map_missing()
				: ''
	);
	const waiting = $derived(
		!!measure && !missing && (raster.state === 'pending' || !classes || !tileJson.data)
	);
	const frame = $derived.by((): MapFrame | null =>
		measure && drawn && classes && !missing
			? {
					...classes,
					value: raster.url,
					none: raster.none,
					title: measure.title,
					label: m.measure_map_alt({
						name,
						title: measure.title,
						count: classes.ramp.length + (raster.horizon === null ? 0 : 1)
					}),
					horizon: raster.horizon,
					streets: !!measure.streets
				}
			: null
	);
	/** The one the map has in view, which the legend is of. */
	let shown = $state.raw<MapFrame | null>(null);
</script>

<div class="absolute inset-0">
	<DeferredComponent
		load={() => import('./ProfileMapImplementation.svelte')}
		props={{
			projectId,
			region,
			frame,
			waiting,
			next: measureName,
			pin,
			credits,
			padding,
			wide,
			name,
			onShown: (next: MapFrame | null) => (shown = next)
		}}
		failureTitle={m.boundary_map_failed()}
	>
		{#snippet pending()}
			<div class="bg-card absolute inset-0">
				<LoadingState size="over" message={m.map_loading()} />
			</div>
		{/snippet}
	</DeferredComponent>
	{#if measure}
		<div
			data-testid="profile-legend"
			class="bg-card text-card-foreground absolute right-14 bottom-2 left-2 z-10 rounded-xl border px-3 py-1.5 shadow-sm md:right-auto md:bottom-3.5 md:left-14 md:w-76 md:py-2.5"
		>
			{#if missing}
				<p class="text-muted-foreground text-xs">{missing}</p>
			{:else if shown}
				<ClassLegend {...shown} />
			{:else}
				<p class="text-xs font-semibold">{measure.title}</p>
				<Skeleton class="mt-1.5 h-6" />
			{/if}
		</div>
	{/if}
</div>
