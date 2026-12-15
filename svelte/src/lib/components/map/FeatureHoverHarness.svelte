<script lang="ts">
	// Test-only harness: instantiates the controller (it registers `$effect`s, so it
	// needs a component context) and surfaces the hovered and pinned features to the
	// DOM, with how many times the hover changed. Not a route; used by
	// featureHover.svelte.test.ts.
	import type { Map as MlMap } from 'maplibre-gl';
	import { untrack } from 'svelte';
	import {
		createFeatureHover,
		type FeatureHover,
		type HoveredFeature,
		type HoverLayer
	} from './featureHover.svelte';

	// `layers` is a getter, as the controller reads it: a test swaps what it returns
	// under a still pointer without re-rendering (which would re-set `map`).
	let { map, layers }: { map: MlMap; layers: () => ReadonlyMap<string, HoverLayer> } = $props();

	const hover: FeatureHover = createFeatureHover(() => map, { layers: () => layers() });
	let updates = $state(0);
	$effect(() => {
		void hover.current;
		untrack(() => (updates += 1));
	});
	const show = (f: HoveredFeature | null) =>
		f ? `${f.layerId} ${JSON.stringify(f.properties)}` : 'none';
</script>

<output data-testid="hovered">{show(hover.current)}</output>
<output data-testid="pinned">{show(hover.pinned)}</output>
<output data-testid="missed">{hover.missed?.why ?? 'none'}</output>
<output data-testid="missedAt">{JSON.stringify(hover.missed?.lngLat)}</output>
<output data-testid="missedOver">{show(hover.missed?.over ?? null)}</output>
<output data-testid="updating">{hover.updating}</output>
<output data-testid="reads">{hover.reads}</output>
<output data-testid="updates">{updates}</output>
<button data-testid="dismiss" onclick={hover.dismiss}>dismiss</button>
<button data-testid="unpin" onclick={hover.unpin}>unpin</button>
