<script lang="ts">
	import { LAYER_CATALOG, resolveLayerStyle } from '#lib/components/layers/layerCatalog.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import PreferenceSection from './PreferenceSection.svelte';
	import LayerStyleRow from './LayerStyleRow.svelte';

	const prefs = $derived(prefsStore.prefs);
</script>

<PreferenceSection
	title="Layer styling"
	description="Control each overlay's color, line width or point size, and opacity. These settings affect display only."
>
	<div class="overflow-hidden rounded-lg border">
		<div
			class="bg-muted/20 flex flex-col gap-1 border-b px-3 py-3 sm:flex-row sm:items-center sm:justify-between"
		>
			<div>
				<div class="text-sm font-semibold">Color, width and opacity</div>
				<p class="text-muted-foreground text-xs">
					Per-layer styling controls for the map overlays.
				</p>
			</div>
			<div class="text-muted-foreground flex flex-wrap gap-1 text-xs">
				<span class="rounded-md border px-1.5 py-0.5">Color</span>
				<span class="rounded-md border px-1.5 py-0.5">Width / size</span>
				<span class="rounded-md border px-1.5 py-0.5">Opacity</span>
			</div>
		</div>
		<div
			class="bg-muted/40 text-muted-foreground hidden grid-cols-[minmax(140px,0.9fr)_120px_96px_minmax(180px,1fr)_36px] items-center gap-3 border-b px-3 py-2 text-xs font-medium lg:grid"
		>
			<span>Layer</span>
			<span>Color</span>
			<span>Size</span>
			<span>Opacity</span>
			<span class="text-right">Reset</span>
		</div>
		<div class="divide-border divide-y">
			{#each LAYER_CATALOG as layer (layer.slug)}
				{@const style = resolveLayerStyle(layer.slug, layer.color, prefs)}
				{@const overridden = !!prefs.layers[layer.slug]}
				<LayerStyleRow
					{layer}
					{style}
					{overridden}
					onColor={(color) => prefsStore.setLayerStyle(layer.slug, { color })}
					onSize={(size) => prefsStore.setLayerStyle(layer.slug, { size })}
					onOpacity={(opacity) => prefsStore.setLayerStyle(layer.slug, { opacity })}
					onReset={() => prefsStore.resetLayer(layer.slug)}
				/>
			{/each}
		</div>
	</div>
</PreferenceSection>
