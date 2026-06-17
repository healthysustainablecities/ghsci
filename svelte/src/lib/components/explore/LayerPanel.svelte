<script lang="ts">
	// Floating layer toggle panel. Each row binds its layer's `visible` flag (the
	// parent owns the $state array, so toggling here drives the map directly).
	//
	// Two row kinds:
	//  • Flat-fill / line / circle layers expose an editable colour swatch — picking
	//    a colour writes a per-layer override to the preferences store (keyed by
	//    stable type_slug), which the map paints from immediately; the ↺ button
	//    (shown only when an override exists) reverts to the default. The swatch
	//    shows the layer's ON-MAP appearance (its colour at its opacity, over white)
	//    so it matches what's drawn.
	//  • Choropleth layers (e.g. grid cells by population) have no single colour, so
	//    they show a static ramp chip instead and, while visible, a graduated legend
	//    below the row whose swatches are built from the SAME data the map uses.
	import { RotateCcw } from '@lucide/svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { resolveLayerStyle } from './layerCatalog';
	import { paletteRamp } from './palettes';
	import ChoroplethLegend from './ChoroplethLegend.svelte';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	let { layers, projectId }: { layers: VisibleLayer[]; projectId: string } = $props();

	const prefs = $derived(prefsStore.prefs);
	// Reflects the selected palette (updates live when it changes in Preferences).
	const rampCss = $derived(`linear-gradient(to right, ${paletteRamp(prefs.palette).join(',')})`);
</script>

<div
	class="bg-card/95 text-card-foreground absolute top-4 right-4 z-10 w-64 space-y-3 rounded-xl border p-4 shadow-lg backdrop-blur"
>
	<h2 class="text-muted-foreground text-xs font-semibold tracking-wide uppercase">Layers</h2>
	<ul class="space-y-2">
		{#each layers as layer (layer.type_slug)}
			{@const style = resolveLayerStyle(layer.type_slug, layer.color, prefs)}
			<li class="space-y-1.5 text-sm">
				<div class="flex items-center gap-2">
					<input
						type="checkbox"
						bind:checked={layer.visible}
						class="accent-current"
						aria-label={`Show ${layer.name}`}
					/>
					{#if layer.choropleth_attribute}
						<!-- Graduated layer: a static ramp chip (no single colour to edit). -->
						<span
							class="inline-block size-4 shrink-0 rounded-sm border"
							style={`background:${rampCss}`}
							title={`${layer.name} (graduated)`}
						></span>
					{:else}
						<!-- Chip = colour at the layer's opacity over white (matches the map over
							the light basemap); the invisible native picker fills it for editing. -->
						<label
							class="relative inline-block size-4 shrink-0 cursor-pointer overflow-hidden rounded-sm border bg-white"
							title={`Color for ${layer.name}`}
						>
							<span
								class="absolute inset-0"
								style={`background-color:${style.color};opacity:${style.opacity}`}
							></span>
							<input
								type="color"
								value={style.color}
								aria-label={`Color for ${layer.name}`}
								class="absolute inset-0 cursor-pointer opacity-0"
								oninput={(e) =>
									prefsStore.setLayerStyle(layer.type_slug, { color: e.currentTarget.value })}
							/>
						</label>
					{/if}
					<span class="flex-1 truncate">{layer.name}</span>
					{#if !layer.choropleth_attribute && prefs.layers[layer.type_slug]?.color}
						<button
							type="button"
							class="text-muted-foreground hover:text-foreground shrink-0"
							title="Reset to default color"
							aria-label={`Reset ${layer.name} color`}
							onclick={() => prefsStore.clearLayerStyle(layer.type_slug, 'color')}
						>
							<RotateCcw class="size-3.5" />
						</button>
					{/if}
					<span class="text-muted-foreground shrink-0 font-mono text-xs">
						{layer.count.toLocaleString()}
					</span>
				</div>
				{#if layer.choropleth_attribute && layer.visible}
					<ChoroplethLegend {layer} {projectId} />
				{/if}
			</li>
		{/each}
	</ul>
</div>
