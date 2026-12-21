<script lang="ts">
	// A raster layer's legend, in its row of the layer panel: the classes the map
	// paints, low to high, from the same TileJSON and the same scale
	// (`RasterInputLayer` shares the fetch, so this costs none).
	import { legendClasses } from '#lib/choropleth/index.js';
	import { useRasterTileJson, type LayerManifestEntry } from '#lib/api/layers.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import * as m from '#lib/paraglide/messages.js';
	import { legendFormatter, rasterLayerPaint } from './layerCatalog';

	let { layer, url, label }: { layer: LayerManifestEntry; url: string; label: string } = $props();

	const tileJson = useRasterTileJson(() => url);
	const scale = $derived(
		tileJson.data &&
			rasterLayerPaint(layer, tileJson.data.percentiles, prefsStore.prefs, projectStore.config)
				.scale
	);
	const rows = $derived(scale ? legendClasses(scale, null) : []);
	const text = $derived(
		legendFormatter(
			rows.flatMap((row) => [row.low, row.high]),
			layer
		)
	);
	// What the numbers are, once: a unit on every row would drown them.
	const caption = $derived(
		[layer.unit_label, layer.type_slug.endsWith('_hot_season') && m.layer_hot_season_composite()]
			.filter(Boolean)
			.join(' · ')
	);
</script>

{#if rows.length}
	<div
		class="text-muted-foreground mt-1.5 ml-7 space-y-0.5 text-xs"
		data-testid={`raster-legend-${layer.id}`}
	>
		{#if caption}<p id={`raster-legend-caption-${layer.id}`}>{caption}</p>{/if}
		<ul
			class="space-y-0.5 tabular-nums"
			aria-describedby={caption ? `raster-legend-caption-${layer.id}` : undefined}
			aria-label={m.layer_legend_for({ name: label })}
		>
			{#each rows as row, index (index)}
				<li class="flex items-center gap-2">
					<span
						class="border-border/60 h-2.5 w-4 shrink-0 rounded-[2px] border"
						style={`background:${row.color}`}
					></span>
					<span aria-hidden="true">{text(row.low)}–{text(row.high)}</span>
					<span class="sr-only">
						{m.legend_range({ low: text(row.low), high: text(row.high) })}
					</span>
				</li>
			{/each}
		</ul>
	</div>
{/if}
