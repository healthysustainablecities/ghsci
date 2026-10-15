<script lang="ts">
	// Test-only harness: instantiates the hover controller (it registers `$effect`s,
	// so it needs a component context) and surfaces the hovered feature to the DOM,
	// with how many times it changed. Not a route; used by featureHover.svelte.test.ts.
	import type { Map as MlMap } from 'maplibre-gl';
	import { untrack } from 'svelte';
	import { createFeatureHover, type FeatureHover, type HoverLayer } from './featureHover.svelte';

	// `layers` is a getter, as the controller reads it: a test swaps what it returns
	// under a still pointer without re-rendering (which would re-set `map`).
	let { map, layers }: { map: MlMap; layers: () => ReadonlyMap<string, HoverLayer> } = $props();

	const hover: FeatureHover = createFeatureHover(() => map, { layers: () => layers() });
	let updates = $state(0);
	$effect(() => {
		void hover.current;
		untrack(() => (updates += 1));
	});
</script>

<output data-testid="hovered"
	>{hover.current
		? `${hover.current.layerId} ${JSON.stringify(hover.current.properties)}${hover.current.aggregate ? ' aggregate' : ''}`
		: 'none'}</output
>
<output data-testid="updates">{updates}</output>
