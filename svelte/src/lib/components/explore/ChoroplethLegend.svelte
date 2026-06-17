<script lang="ts">
	// Graduated legend for a choropleth MANIFEST layer (e.g. grid cells by
	// population). A thin wrapper over the generic GraduatedLegend: it classifies the
	// layer's per-feature values CLIENT-side into the SAME scale the map paints
	// (shared classification + palette prefs, and the same shared GeoJSON query as
	// `GeoJsonLayer` — same TanStack key → same cached values → identical scale, so
	// legend and map can't drift). Keeps the Explore layer-panel's `pl-6` indent.
	import { layerGeojsonQuery, type LayerManifestEntry } from '$lib/api/layers';
	import { choroplethScale } from '$lib/choropleth';
	import { paletteRamp } from './palettes';
	import { attrLabel, resolveClassification } from './layerCatalog';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import GraduatedLegend from './GraduatedLegend.svelte';

	let { projectId, layer }: { projectId: string; layer: LayerManifestEntry } = $props();

	const attr = $derived(layer.choropleth_attribute);
	// Shares the cache key with GeoJsonLayer's fetch; only enabled for a choropleth.
	const features = layerGeojsonQuery(
		() => projectId,
		() => layer.type_slug,
		() => !!attr
	);

	const values = $derived.by<number[]>(() => {
		if (!attr || !features.data) return [];
		return features.data.features
			.map((f) => f.properties?.[attr])
			.filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
	});

	const scale = $derived(
		attr
			? choroplethScale(
					values,
					resolveClassification(layer.type_slug, prefsStore.prefs),
					paletteRamp(
						prefsStore.prefs.palette,
						resolveClassification(layer.type_slug, prefsStore.prefs).classes
					)
				)
			: null
	);
	const label = $derived(attr ? attrLabel(attr) : '');
</script>

{#if scale}
	<div class="pl-6">
		<GraduatedLegend {scale} {label} />
	</div>
{/if}
