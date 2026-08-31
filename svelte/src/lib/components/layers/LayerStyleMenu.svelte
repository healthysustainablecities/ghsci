<script lang="ts">
	// Per-layer styling, behind one deliberate affordance on the row's trailing edge.
	//
	// The controls used to sit inline next to the visibility checkbox, which put two
	// same-sized squares side by side and made the count column jump every time an
	// override appeared or was reset. Docked GIS clients (ArcGIS Pro, QGIS) and web
	// map tools (Felt, Kepler, Mapbox Studio) all moved styling off the row and
	// behind a menu for the same reason: the row is for finding and toggling a
	// layer, not for editing it.
	//
	// The controls themselves — and the size bounds — are the Preferences route's,
	// not a second set: `layerSizeSpec`/`clampLayerSize` are shared, so a width
	// clamped here clamps identically there.
	import { MoreHorizontal, RotateCcw } from '@lucide/svelte';
	import { Popover } from 'bits-ui';
	import { ColorInput } from '$lib/components/ui/color-input';
	import { Input } from '$lib/components/ui/input';
	import { Slider } from '$lib/components/ui/slider';
	import PaletteSelect from '$lib/components/preferences/PaletteSelect.svelte';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { clampLayerSize, layerSizeSpec } from './layerCatalog';
	import type { RenderKind, ResolvedLayerStyle } from './paint';

	let {
		slug,
		label,
		renderAs,
		style,
		choropleth = false,
		overridden = false,
		class: className
	}: {
		slug: string;
		label: string;
		renderAs: RenderKind;
		style: ResolvedLayerStyle;
		/** Graduated layers take their colours from the app-wide palette, so they
		 *  expose that instead of a single colour. */
		choropleth?: boolean;
		overridden?: boolean;
		class?: string;
	} = $props();

	let open = $state(false);

	const spec = $derived(layerSizeSpec(renderAs));
	const pct = (n: number) => `${Math.round(n * 100)}%`;

	function commitSize(raw: string): void {
		const size = clampLayerSize(raw, renderAs);
		if (size !== null) prefsStore.setLayerStyle(slug, { size });
	}
</script>

<Popover.Root bind:open>
	<Popover.Trigger
		type="button"
		aria-label={`Style ${label}`}
		title={`Style ${label}`}
		data-testid={`layer-style-${slug}`}
		class={[
			'text-muted-foreground hover:text-accent-foreground hover:bg-accent focus-visible:ring-ring/50 flex size-6 shrink-0 items-center justify-center rounded-md outline-none focus-visible:ring-2',
			className
		]}
	>
		<MoreHorizontal class="size-4" />
	</Popover.Trigger>

	<Popover.Portal>
		<Popover.Content
			align="end"
			sideOffset={6}
			class="bg-popover text-popover-foreground z-50 w-64 rounded-lg border p-3 shadow-md outline-none"
		>
			<div class="flex items-center justify-between gap-2">
				<p class="truncate text-xs font-semibold">{label}</p>
				{#if overridden}
					<button
						type="button"
						class="text-muted-foreground hover:text-accent-foreground inline-flex shrink-0 items-center gap-1 text-[11px]"
						aria-label={`Reset ${label} to defaults`}
						data-testid={`layer-style-reset-${slug}`}
						onclick={() => prefsStore.resetLayer(slug)}
					>
						<RotateCcw class="size-3" />
						Reset
					</button>
				{/if}
			</div>

			{#if choropleth}
				<p class="text-muted-foreground mt-2 mb-2 text-[11px]">
					Graduated colours come from the app-wide palette.
				</p>
				<PaletteSelect class="grid max-h-56 grid-cols-1 gap-1.5 overflow-y-auto" />
			{:else}
				<div class="mt-3 space-y-3">
					<div class="flex items-center justify-between gap-2">
						<span class="text-muted-foreground text-xs">{spec.target} color</span>
						<div class="flex items-center gap-2">
							<span class="text-muted-foreground font-mono text-[11px] uppercase">
								{style.color}
							</span>
							<ColorInput
								value={style.color}
								aria-label={`Color for ${label}`}
								oninput={(e) => prefsStore.setLayerStyle(slug, { color: e.currentTarget.value })}
							/>
						</div>
					</div>

					<div class="flex items-center justify-between gap-2">
						<span class="text-muted-foreground text-xs">{spec.target} {spec.unit}</span>
						<div class="flex items-center gap-1.5">
							<Input
								type="number"
								value={style.size}
								min={spec.min}
								max={spec.max}
								step={spec.step}
								aria-label={`${spec.target} ${spec.unit} for ${label}`}
								data-testid={`layer-size-${slug}`}
								class="h-7 w-16 rounded-md px-2 text-right font-mono text-xs"
								onchange={(e) => commitSize(e.currentTarget.value)}
							/>
							<span class="text-muted-foreground text-xs">px</span>
						</div>
					</div>

					<div class="space-y-1.5">
						<div class="flex items-center justify-between gap-2">
							<span class="text-muted-foreground text-xs">Opacity</span>
							<span class="text-muted-foreground font-mono text-[11px]">{pct(style.opacity)}</span>
						</div>
						<Slider
							value={style.opacity}
							min={0}
							max={1}
							step={0.05}
							onValueChange={(opacity) => prefsStore.setLayerStyle(slug, { opacity })}
						/>
					</div>
				</div>
			{/if}
		</Popover.Content>
	</Popover.Portal>
</Popover.Root>
