<script lang="ts">
	// Test-only harness: instantiates the hover controller (which registers a
	// `$effect`, so it needs a component context) and surfaces the hovered slug to
	// the DOM. Not a route; used by featureHover.svelte.test.ts.
	import type { Map as MlMap } from 'maplibre-gl';
	import { createFeatureHover, type FeatureHover } from './featureHover.svelte';

	let {
		map,
		layerIds,
		sourceToSlug
	}: {
		map: MlMap;
		layerIds: string[];
		sourceToSlug: (s: string) => string | null;
	} = $props();

	const hover: FeatureHover = createFeatureHover(() => map, {
		interactiveLayerIds: () => layerIds,
		sourceToSlug: (s) => sourceToSlug(s)
	});
</script>

<output data-testid="slug">{hover.current?.slug ?? 'none'}</output>
