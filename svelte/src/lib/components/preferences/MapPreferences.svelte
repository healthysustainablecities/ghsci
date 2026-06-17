<script lang="ts">
	// App-level map display knobs, one section per layer. Edits write straight to
	// the preferences store (sparse per-layer overrides), which autosaves to
	// localStorage and drives the Explore map's paint live. The layer list +
	// defaults come from the static layer catalog so this works with NO project open.
	import { RotateCcw } from '@lucide/svelte';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { LAYER_CATALOG, resolveLayerStyle } from '$lib/components/explore/layerCatalog';
	import { Slider } from '$lib/components/ui/slider';
	import { Switch } from '$lib/components/ui/switch';
	import { Button } from '$lib/components/ui/button';
	import { ColorInput } from '$lib/components/ui/color-input';
	import PaletteSelect from '$lib/components/preferences/PaletteSelect.svelte';
	import ClassificationSelect from '$lib/components/preferences/ClassificationSelect.svelte';

	const prefs = $derived(prefsStore.prefs);

	const pct = (n: number) => `${Math.round(n * 100)}%`;
	// With zoom-scaling on, a pixel size is the width at a typical zoom (it grows as
	// you zoom in), so the label says so; off, it is the exact width at every zoom.
	const sizeLabel = (n: number) => (prefs.zoomScaling ? `${n} px · at typical zoom` : `${n} px`);
	// What the size slider controls, per render kind.
	const sizeName = (kind: string) =>
		kind === 'line' ? 'Line width' : kind === 'fill' ? 'Border width' : 'Point size';
</script>

<div class="max-w-xl space-y-8">
	<!-- Global behavior + reset -->
	<div class="flex items-center justify-between gap-4">
		<div class="space-y-0.5">
			<span class="text-sm font-medium">Scale with zoom</span>
			<p class="text-muted-foreground text-xs">
				Geometry grows as you zoom in so detail stays legible (recommended). Turn off for an exact
				pixel size at every zoom.
			</p>
		</div>
		<Switch checked={prefs.zoomScaling} onCheckedChange={(v) => prefsStore.setZoomScaling(v)} />
	</div>

	<!-- Choropleth palette -->
	<div class="space-y-2">
		<div class="space-y-0.5">
			<span class="text-sm font-medium">Choropleth palette</span>
			<p class="text-muted-foreground text-xs">
				Colour ramp for value maps (population density, accessibility, scores) on Explore and
				Results. Perceptually-uniform palettes (Viridis, Magma…) read best on the dark basemap.
			</p>
		</div>
		<PaletteSelect />
	</div>

	<!-- Choropleth classification (method + class count) -->
	<div class="space-y-2">
		<div class="space-y-0.5">
			<span class="text-sm font-medium">Classification</span>
			<p class="text-muted-foreground text-xs">
				How value maps are split into colour classes, and how many. Computed in the browser, so
				changes apply instantly to Explore and Results.
			</p>
		</div>
		<ClassificationSelect />
	</div>

	<!-- One section per layer -->
	<div class="divide-border divide-y">
		{#each LAYER_CATALOG as layer (layer.slug)}
			{@const style = resolveLayerStyle(layer.slug, layer.color, prefs)}
			{@const overridden = !!prefs.layers[layer.slug]}
			<section class="space-y-3 py-5 first:pt-0">
				<div class="flex items-center gap-2">
					<ColorInput
						value={style.color}
						aria-label={`Color for ${layer.name}`}
						oninput={(e) => prefsStore.setLayerStyle(layer.slug, { color: e.currentTarget.value })}
					/>
					<span class="text-sm font-medium">{layer.name}</span>
					<span class="text-muted-foreground text-xs">{layer.renderAs}</span>
					{#if overridden}
						<button
							type="button"
							class="text-muted-foreground hover:text-foreground ml-auto inline-flex items-center gap-1 text-xs"
							title={`Reset ${layer.name} to defaults`}
							onclick={() => prefsStore.resetLayer(layer.slug)}
						>
							<RotateCcw class="size-3" /> Reset
						</button>
					{/if}
				</div>

				<div class="space-y-2">
					<div class="flex items-center justify-between">
						<span class="text-muted-foreground text-xs">{sizeName(layer.renderAs)}</span>
						<span class="text-muted-foreground font-mono text-xs">{sizeLabel(style.size)}</span>
					</div>
					<Slider
						value={style.size}
						min={layer.renderAs === 'circle' ? 1 : 0.25}
						max={layer.renderAs === 'circle' ? 16 : 8}
						step={layer.renderAs === 'circle' ? 1 : 0.25}
						onValueChange={(v) => prefsStore.setLayerStyle(layer.slug, { size: v })}
					/>
				</div>

				{#if layer.renderAs !== 'line'}
					<div class="space-y-2">
						<div class="flex items-center justify-between">
							<span class="text-muted-foreground text-xs">Opacity</span>
							<span class="text-muted-foreground font-mono text-xs">{pct(style.opacity)}</span>
						</div>
						<Slider
							value={style.opacity}
							min={0}
							max={1}
							step={0.05}
							onValueChange={(v) => prefsStore.setLayerStyle(layer.slug, { opacity: v })}
						/>
					</div>
				{/if}
			</section>
		{/each}
	</div>

	<div class="border-t pt-6">
		<Button variant="outline" size="sm" onclick={() => prefsStore.reset()}>Reset all</Button>
	</div>
</div>
