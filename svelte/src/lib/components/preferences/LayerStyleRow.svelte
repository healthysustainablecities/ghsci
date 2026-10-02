<script lang="ts">
	import { RotateCcw } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ColorInput } from '#lib/components/ui/color-input/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import {
		clampLayerSize,
		layerSizeSpec,
		type LayerCatalogEntry
	} from '#lib/components/layers/layerCatalog.js';
	import type { ResolvedLayerStyle } from '#lib/components/layers/paint.js';

	let {
		layer,
		style,
		overridden,
		onColor,
		onSize,
		onOpacity,
		onReset
	}: {
		layer: LayerCatalogEntry;
		style: ResolvedLayerStyle;
		overridden: boolean;
		onColor: (value: string) => void;
		onSize: (value: number) => void;
		onOpacity: (value: number) => void;
		onReset: () => void;
	} = $props();

	const pct = (n: number) => `${Math.round(n * 100)}%`;
	// Shared with the layer panel's styling popover — one definition of what a
	// layer's size means and how far it may go, so the two editors cannot disagree.
	const spec = $derived(layerSizeSpec(layer.renderAs));

	function commitSize(raw: string): void {
		const size = clampLayerSize(raw, layer.renderAs);
		if (size !== null) onSize(size);
	}
</script>

<div
	class="hover:bg-accent grid gap-3 px-3 py-2.5 transition-colors lg:grid-cols-[minmax(140px,0.9fr)_120px_96px_minmax(180px,1fr)_36px] lg:items-center"
>
	<div class="min-w-0">
		<div class="truncate text-sm font-medium">{layer.name}</div>
		<div class="text-muted-foreground text-xs">{spec.target} styling</div>
	</div>

	<div class="grid gap-1.5">
		<span class="text-muted-foreground text-xs lg:hidden">{spec.target} color</span>
		<div class="flex items-center gap-2">
			<ColorInput
				value={style.color}
				aria-label={`Color for ${layer.name}`}
				oninput={(e) => onColor(e.currentTarget.value)}
			/>
			<span class="text-muted-foreground font-mono text-xs uppercase lg:hidden xl:inline">
				{style.color}
			</span>
		</div>
	</div>

	<div class="grid gap-1.5">
		<span class="text-muted-foreground text-xs lg:hidden">{spec.target} {spec.unit}</span>
		<div class="grid grid-cols-[4rem_auto] items-center gap-1.5">
			<Input
				type="number"
				value={style.size}
				min={spec.min}
				max={spec.max}
				step={spec.step}
				aria-label={`${spec.target} ${spec.unit} for ${layer.name}`}
				class="h-7 w-16 rounded-md px-2 text-right font-mono text-xs"
				onchange={(e) => commitSize(e.currentTarget.value)}
			/>
			<span class="text-muted-foreground text-xs">px</span>
		</div>
	</div>

	<div class="grid gap-1.5">
		<span class="text-muted-foreground text-xs lg:hidden">{spec.target} opacity</span>
		<div class="grid grid-cols-[1fr_2.75rem] items-center gap-3">
			<Slider value={style.opacity} min={0} max={1} step={0.05} onValueChange={onOpacity} />
			<span class="text-muted-foreground text-right font-mono text-xs">{pct(style.opacity)}</span>
		</div>
	</div>

	<div class="flex min-h-7 justify-start lg:justify-end">
		{#if overridden}
			<Button
				type="button"
				variant="ghost"
				size="icon"
				title={`Reset ${layer.name} to defaults`}
				aria-label={`Reset ${layer.name} to defaults`}
				onclick={onReset}
			>
				<RotateCcw class="size-4" />
			</Button>
		{/if}
	</div>
</div>
