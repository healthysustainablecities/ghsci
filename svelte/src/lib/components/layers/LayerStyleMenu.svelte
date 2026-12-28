<script lang="ts">
	// Per-layer styling, behind one menu on the row's trailing edge: the row is for
	// finding and toggling a layer. Inline, the controls put a second square beside the
	// checkbox and made the count column jump with each override.
	import { MoreHorizontal, RotateCcw } from '@lucide/svelte';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import { ColorInput } from '#lib/components/ui/color-input/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { cn } from '#lib/utils.js';
	import { clampLayerSize, layerSizeSpec } from './layerCatalog';
	import type { RenderKind, ResolvedLayerStyle } from './paint';
	import { wholePercent } from './shareText';

	let {
		id,
		label,
		renderAs,
		style,
		overridden = false,
		class: className
	}: {
		id: string;
		label: string;
		renderAs: RenderKind;
		style: ResolvedLayerStyle;
		overridden?: boolean;
		class?: string;
	} = $props();

	let open = $state(false);

	const spec = $derived(layerSizeSpec(renderAs));

	function commitSize(raw: string): void {
		const size = clampLayerSize(raw, renderAs);
		if (size !== null) prefsStore.setLayerStyle(id, { size });
	}
</script>

<Popover.Root bind:open>
	<Popover.Trigger
		type="button"
		aria-label={m.layer_style({ label })}
		title={m.layer_style({ label })}
		data-testid={`layer-style-${id}`}
		class={cn(
			buttonVariants({ variant: 'ghost', size: 'icon-xs' }),
			'text-muted-foreground touch-area pointer-coarse:min-h-6 pointer-coarse:min-w-6',
			className
		)}
	>
		<MoreHorizontal class="size-4" />
	</Popover.Trigger>

	<Popover.Content align="end" aria-label={m.layer_style({ label })} class="w-64 p-3">
		<div class="flex items-center justify-between gap-2">
			<p class="truncate text-xs font-semibold">{label}</p>
			{#if overridden}
				<button
					type="button"
					class="text-muted-foreground hover:text-accent-foreground touch-area inline-flex shrink-0 items-center gap-1 text-2xs"
					aria-label={m.layer_style_reset_label({ label })}
					data-testid={`layer-style-reset-${id}`}
					onclick={() => prefsStore.resetLayer(id)}
				>
					<RotateCcw class="size-3" />
					{m.layer_style_reset()}
				</button>
			{/if}
		</div>

		<div class="mt-3 space-y-3">
			<div class="flex items-center justify-between gap-2">
				<span class="text-muted-foreground text-xs">{spec.color()}</span>
				<div class="flex items-center gap-2">
					<span class="text-muted-foreground font-mono text-2xs uppercase">
						{style.color}
					</span>
					<ColorInput
						value={style.color}
						aria-label={m.layer_style_color_for({ label })}
						oninput={(e) => prefsStore.setLayerStyle(id, { color: e.currentTarget.value })}
					/>
				</div>
			</div>

			<div class="flex items-center justify-between gap-2">
				<span class="text-muted-foreground text-xs">{spec.size()}</span>
				<div class="flex items-center gap-1.5">
					<Input
						type="number"
						value={style.size}
						min={spec.min}
						max={spec.max}
						step={spec.step}
						aria-label={m.layer_style_size_for({ size: spec.size(), label })}
						data-testid={`layer-size-${id}`}
						class="h-7 w-16 rounded-md px-2 text-right font-mono text-xs"
						onchange={(e) => commitSize(e.currentTarget.value)}
					/>
					<span class="text-muted-foreground text-xs">px</span>
				</div>
			</div>

			<div class="space-y-1.5">
				<div class="flex items-center justify-between gap-2">
					<span class="text-muted-foreground text-xs">{m.layer_style_opacity()}</span>
					<span class="text-muted-foreground font-mono text-2xs">
						{wholePercent(style.opacity)}
					</span>
				</div>
				<Slider
					value={style.opacity}
					min={0.1}
					max={1}
					step={0.05}
					ariaLabel={m.layer_style_opacity_for({ label })}
					onValueChange={(opacity) => prefsStore.setLayerStyle(id, { opacity })}
				/>
			</div>
		</div>
	</Popover.Content>
</Popover.Root>
