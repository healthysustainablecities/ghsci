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
	//    they are represented by the layer name only; the graduated legend lives as
	//    a dedicated map overlay so the panel stays a compact visibility control.
	import { RotateCcw } from '@lucide/svelte';
	import type { LayerManifestEntry } from '$lib/api/layers';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { CATALOG_BY_SLUG, resolveLayerStyle } from './layerCatalog';
	import PaletteMenu from './PaletteMenu.svelte';

	type VisibleLayer = LayerManifestEntry & { visible: boolean };

	let { layers }: { layers: VisibleLayer[] } = $props();

	const prefs = $derived(prefsStore.prefs);

	function displayName(layer: VisibleLayer): string {
		return CATALOG_BY_SLUG[layer.type_slug]?.name ?? layer.name;
	}
</script>

<div
	class="absolute top-16 right-3 left-3 z-10 max-h-[42vh] w-auto space-y-2 overflow-y-auto rounded-lg border border-white/15 bg-zinc-950/88 p-3 text-white shadow-xl shadow-black/25 backdrop-blur sm:top-4 sm:right-4 sm:left-auto sm:max-h-[calc(100vh-2rem)] sm:w-72"
>
	<h2 class="px-1 text-[11px] font-semibold tracking-wide text-white/55 uppercase">Layers</h2>
	<ul class="space-y-1">
		{#each layers as layer (layer.type_slug)}
			{@const style = resolveLayerStyle(layer.type_slug, layer.color, prefs)}
			{@const label = displayName(layer)}
			<li
				class="rounded-md px-1.5 py-1.5 text-sm transition-colors hover:bg-white/8 focus-within:bg-white/8"
				data-testid={`layer-row-${layer.type_slug}`}
			>
				<div class="flex items-center gap-2">
					<input
						type="checkbox"
						bind:checked={layer.visible}
						class="size-3.5 accent-white"
						aria-label={`Show ${label}`}
					/>
					{#if layer.choropleth_attribute}
						<PaletteMenu label={`Change ${label} palette`} />
					{:else}
						<!-- Chip = colour at the layer's opacity over white (matches the map over
							the light basemap); the invisible native picker fills it for editing. -->
						<label
							class="relative inline-block size-4 shrink-0 cursor-pointer overflow-hidden rounded-sm border border-white/45 bg-white"
							title={`Color for ${label}`}
						>
							<span
								class="absolute inset-0"
								style={`background-color:${style.color};opacity:${style.opacity}`}
							></span>
							<input
								type="color"
								value={style.color}
								aria-label={`Color for ${label}`}
								class="absolute inset-0 cursor-pointer opacity-0"
								oninput={(e) =>
									prefsStore.setLayerStyle(layer.type_slug, { color: e.currentTarget.value })}
							/>
						</label>
					{/if}
					<span class="min-w-0 flex-1">
						<span class="block truncate font-medium leading-5 text-white/92">{label}</span>
					</span>
					{#if !layer.choropleth_attribute && prefs.layers[layer.type_slug]?.color}
						<button
							type="button"
							class="shrink-0 text-white/50 hover:text-white"
							title="Reset to default color"
							aria-label={`Reset ${label} color`}
							onclick={() => prefsStore.clearLayerStyle(layer.type_slug, 'color')}
						>
							<RotateCcw class="size-3.5" />
						</button>
					{/if}
					<span class="shrink-0 font-mono text-xs text-white/50 tabular-nums">
						{layer.count.toLocaleString()}
					</span>
				</div>
			</li>
		{/each}
	</ul>
</div>
