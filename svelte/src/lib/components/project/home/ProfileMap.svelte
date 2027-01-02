<script module lang="ts">
	const loadMap = () => import('./ProfileMapImplementation.svelte');
</script>

<script lang="ts">
	// The profile's one map: the raster of the measure chosen, in the squares it was
	// computed in, over the study area, with its legend. MapLibre loads only once it is
	// on the page. A raster that is not to be had is a line of text in the legend's place.
	import type { Geometry } from 'geojson';
	import type { PaddingOptions } from 'maplibre-gl';
	import { MediaQuery } from 'svelte/reactivity';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { useRasterTileJson } from '#lib/api/layers.js';
	import { resultClassesQuery } from '#lib/api/results.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatHeadline, PHONE_LAYOUT } from '#lib/utils.js';
	import type { MapFrame, MapRaster } from './profileMap.js';
	import { formatOf, scaleFor, type MeasureMap } from './topics.js';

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
		wide = true,
		answered = false,
		bare = false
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
		/** The address search has an answer over the map, which `padding` leaves room for: on a
		 *  phone a sheet, over the legend too, as high as `padding.bottom`. */
		answered?: boolean;
		/** Without its buttons: a phone's answer has its whole list open over them. */
		bare?: boolean;
	} = $props();

	const phone = new MediaQuery(PHONE_LAYOUT, false);
	/** On a phone the legend is one line under the map, and opens in place. */
	const row = $derived(phone.current && !wide);
	const covered = $derived(answered && !wide);
	/** The legend's, which is under the map and not part of it. */
	let legendHeight = $state(0);
	/** A phone's answer covers the legend: closed, none of it shows over a short one. */
	let legendOpen = $state(false);
	$effect(() => {
		if (covered) legendOpen = false;
	});
	const room = $derived(
		covered && measure
			? { ...padding, bottom: Math.max((padding.bottom ?? 0) - legendHeight, 0) }
			: padding
	);

	// A city where no point reached the destination has only its no-result squares.
	// One kept from an earlier visit waits for the server to say it still stands.
	const drawn = $derived(
		measure && raster.state !== 'pending' ? (raster.url ?? raster.none) : null
	);
	const tileJson = useRasterTileJson(() => drawn);
	const scale = $derived(
		measure && (raster.own?.scale ?? scaleFor(measure, tileJson.data?.percentiles))
	);
	const missing = $derived(
		raster.state === 'busy'
			? m.profile_map_busy()
			: (raster.state === 'ready' && !drawn) || tileJson.failed
				? m.profile_map_missing()
				: ''
	);
	const waiting = $derived(
		!!measure && !missing && (raster.state === 'pending' || !scale || !tileJson.data)
	);
	const frame = $derived.by((): MapFrame | null => {
		if (!measure || !drawn || !scale || missing) return null;
		const { title, benchmark, formatUnit } = measure;
		const own = raster.own?.legend;
		const legend = {
			title,
			fullName: title,
			benchmark,
			format: formatOf(measure, scale),
			formatUnit,
			formatBar: own ? undefined : formatHeadline,
			...own,
			notes: [...(measure.streets ? [m.about_blank_squares()] : []), ...(own?.notes ?? [])]
		};
		return {
			value: raster.url,
			none: raster.none,
			scale,
			tally: raster.tally,
			resultSetId: raster.resultSetId,
			legend,
			label: m.measure_map_alt({ name, title: legend.fullName, count: scale.colors.length })
		};
	});
	/** The one the map has in view, which the legend is of. */
	let shown = $state.raw<MapFrame | null>(null);

	// A grid result is counted at the limits of the map in view, known with its raster.
	const counts = resultClassesQuery(
		() => projectId,
		() => shown?.resultSetId ?? null,
		() => shown?.scale.breaks ?? [],
		() => null
	);
	const countsFailure = lastFailure(counts);
	const counted = $derived.by(() => {
		// All of them first: a query tells only of the fields that were read.
		const { data, isPending } = counts;
		const failed = countsFailure.current !== null;
		if (!shown?.resultSetId) return { classes: shown?.tally ?? null, counting: false };
		return {
			// Right after a switch the counts can still be the last measure's.
			classes: data?.resultSetId === shown.resultSetId ? data : null,
			counting: isPending && !failed
		};
	});
</script>

<div class="absolute inset-0 flex flex-col">
	<!-- The map's credit stands over a phone's answer, as its city does. -->
	<div
		class={[
			'relative min-h-0 flex-1 md:absolute md:inset-0',
			bare && '[&_[data-map-controls]]:hidden'
		]}
		style:--map-foot={covered ? `${room.bottom}px` : undefined}
	>
		<DeferredComponent
			load={loadMap}
			props={{
				projectId,
				region,
				frame,
				waiting,
				next: measureName,
				pin,
				credits,
				padding: room,
				answered,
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
	</div>
	{#if measure}
		<!-- Under the map on a phone, where it would hide the city; else over its corner, and
			 under the address search however short the map is. Under a phone's answer it is closed
			 and out of reach. -->
		<div
			bind:offsetHeight={legendHeight}
			data-testid="profile-legend"
			inert={covered}
			class={[
				'bg-card text-card-foreground border-t px-4',
				!row && 'py-2',
				'md:absolute md:bottom-3.5 md:left-14 md:z-10 md:max-h-[calc(100%-4.25rem)] md:w-60 md:overflow-y-auto md:rounded-lg md:border md:p-2.5 md:shadow-sm'
			]}
		>
			{#if missing}
				<p class={['text-muted-foreground text-xs', row && 'flex min-h-11 items-center']}>
					{missing}
				</p>
			{:else if shown}
				<GraduatedLegend
					{...shown.legend}
					scale={shown.scale}
					{...counted}
					layout={row ? 'row' : 'card'}
					expanded={legendOpen}
					onExpanded={(open) => (legendOpen = open)}
				/>
			{:else if row}
				<div class="flex h-11 items-center gap-2.5">
					<p class="text-muted-foreground min-w-0 truncate text-xs">{measure.title}</p>
					<Skeleton class="h-2 min-w-28 flex-1" />
				</div>
			{:else}
				<p class="text-xs font-semibold">{measure.title}</p>
				<Skeleton class="mt-1.5 h-6" />
			{/if}
		</div>
	{/if}
</div>
