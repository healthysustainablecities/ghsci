<script lang="ts">
	import { RotateCcw } from '@lucide/svelte';
	import { Button } from '$lib/components/ui/button';
	import { ColorInput } from '$lib/components/ui/color-input';
	import { Input } from '$lib/components/ui/input';
	import { Slider } from '$lib/components/ui/slider';
	import type { LayerCatalogEntry } from '$lib/components/explore/layerCatalog';
	import type { ResolvedLayerStyle } from '$lib/components/explore/paint';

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
	const styleTarget = $derived(
		layer.renderAs === 'line' ? 'Line' : layer.renderAs === 'fill' ? 'Border' : 'Point'
	);
	const sizeUnit = $derived(
		layer.renderAs === 'line' ? 'width' : layer.renderAs === 'fill' ? 'width' : 'size'
	);
	const sizeMin = $derived(layer.renderAs === 'circle' ? 1 : 0.25);
	const sizeMax = $derived(layer.renderAs === 'circle' ? 16 : 8);
	const sizeStep = $derived(layer.renderAs === 'circle' ? 1 : 0.25);

	function commitSize(raw: string): void {
		const parsed = Number(raw);
		if (!Number.isFinite(parsed)) return;
		const clamped = Math.max(sizeMin, Math.min(sizeMax, parsed));
		onSize(Math.round(clamped / sizeStep) * sizeStep);
	}
</script>

<div
	class="hover:bg-muted/20 grid gap-3 px-3 py-2.5 transition-colors lg:grid-cols-[minmax(140px,0.9fr)_120px_96px_minmax(180px,1fr)_36px] lg:items-center"
>
	<div class="min-w-0">
		<div class="truncate text-sm font-medium">{layer.name}</div>
		<div class="text-muted-foreground text-xs">{styleTarget} styling</div>
	</div>

	<div class="grid gap-1.5">
		<span class="text-muted-foreground text-xs lg:hidden">{styleTarget} color</span>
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
		<span class="text-muted-foreground text-xs lg:hidden">{styleTarget} {sizeUnit}</span>
		<div class="grid grid-cols-[4rem_auto] items-center gap-1.5">
			<Input
				type="number"
				value={style.size}
				min={sizeMin}
				max={sizeMax}
				step={sizeStep}
				aria-label={`${styleTarget} ${sizeUnit} for ${layer.name}`}
				class="h-7 w-16 rounded-md px-2 text-right font-mono text-xs"
				onchange={(e) => commitSize(e.currentTarget.value)}
			/>
			<span class="text-muted-foreground text-xs">px</span>
		</div>
	</div>

	<div class="grid gap-1.5">
		<span class="text-muted-foreground text-xs lg:hidden">{styleTarget} opacity</span>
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
