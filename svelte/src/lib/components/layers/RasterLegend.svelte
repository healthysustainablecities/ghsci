<script lang="ts">
	// A raster layer's legend, in its row of the layer panel: the classes the map
	// paints, low to high, from the same values and the same scale (`RasterLayer`
	// shares the request, so this costs none).
	import { legendClasses } from '#lib/choropleth/index.js';
	import { layerRasterQuery, type LayerManifestEntry } from '#lib/api/layers.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatRasterValue, rasterScale } from './layerCatalog';
	import { decodeRaster, rasterValues } from './raster';

	let { layer, label }: { layer: LayerManifestEntry; label: string } = $props();

	const raster = layerRasterQuery(() => layer.raster_url ?? null);
	const scale = $derived(
		raster.data
			? rasterScale(
					layer.type_slug,
					layer.value_unit,
					prefsStore.prefs,
					rasterValues(decodeRaster(raster.data))
				)
			: null
	);
	const rows = $derived(scale ? legendClasses(scale, null) : []);
	const text = (value: number) => formatRasterValue(value, layer.value_unit);
</script>

{#if rows.length}
	<ul
		class="text-muted-foreground mt-1.5 ml-7 space-y-0.5 text-xs tabular-nums"
		aria-label={m.layer_legend_for({ name: label })}
		data-testid={`raster-legend-${layer.type_slug}`}
	>
		{#each rows as row, index (index)}
			<li class="flex items-center gap-2">
				<span
					class="border-border/60 h-2.5 w-4 shrink-0 rounded-[2px] border"
					style={`background:${row.color}`}
				></span>
				<span aria-hidden="true">{text(row.low)}–{text(row.high)}</span>
				<span class="sr-only">{m.legend_range({ low: text(row.low), high: text(row.high) })}</span>
			</li>
		{/each}
	</ul>
{/if}
