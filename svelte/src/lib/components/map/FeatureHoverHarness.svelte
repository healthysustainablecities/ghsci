<script lang="ts">
	// Test-only harness: instantiates the hover controller (it registers `$effect`s,
	// so it needs a component context) and surfaces the hovered feature to the DOM.
	// Not a route; used by featureHover.svelte.test.ts.
	import type { Map as MlMap } from 'maplibre-gl';
	import { createFeatureHover, type FeatureHover, type HoverLayer } from './featureHover.svelte';

	let { map, layers }: { map: MlMap; layers: ReadonlyMap<string, HoverLayer> } = $props();

	const hover: FeatureHover = createFeatureHover(() => map, { layers: () => layers });
</script>

<output data-testid="hovered"
	>{hover.current
		? `${hover.current.layerId} ${JSON.stringify(hover.current.properties)}`
		: 'none'}</output
>
