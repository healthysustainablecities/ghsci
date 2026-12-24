<script lang="ts">
	// The shared map (`MapStage`), on this page: `BaseMap`'s props, and its layers as
	// children. For a page's one main map; a second map on a page is a `BaseMap`.
	import type { Map as MlMap } from 'maplibre-gl';
	import { cn } from '#lib/utils.js';
	import MapStage from './MapStage.svelte';
	import { mapStage, type StagedMapProps } from './mapStage.svelte.js';

	let {
		map = $bindable(),
		class: className = 'h-full w-full',
		...props
	}: StagedMapProps & { map?: MlMap } = $props();

	mapStage.component = MapStage;
</script>

<div
	class={cn('bg-card overflow-hidden', className)}
	{@attach (slot: HTMLElement) => mapStage.enter({ slot, props, setMap: (given) => (map = given) })}
></div>
