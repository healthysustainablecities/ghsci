<script lang="ts">
	import { Check } from '@lucide/svelte';
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { PALETTES, paletteRamp } from '#lib/components/layers/palettes.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import PaletteSwatches from '#lib/components/layers/PaletteSwatches.svelte';

	// `class` overrides the grid so a narrow host — the layer panel's styling
	// popover — can force a single column. The viewport breakpoints below are
	// meaningless inside a 256px popover.
	let { class: className }: { class?: string } = $props();

	const selected = $derived(prefsStore.prefs.palette);
	const classes = $derived(prefsStore.prefs.classification.classes);
</script>

<RadioGroup.Root
	value={selected}
	onValueChange={(value) => prefsStore.setPalette(value)}
	aria-label={m.palette_label()}
	class={className ?? 'grid gap-1.5 sm:grid-cols-2 xl:grid-cols-3'}
>
	{#each PALETTES as p (p.id)}
		{@const swatches = paletteRamp(p.id, classes)}
		<RadioGroup.Item value={p.id}>
			{#snippet child({ props, checked })}
				<button
					{...props}
					data-testid={`palette-${p.id}`}
					class={cn(
						'focus-visible:ring-ring grid w-full grid-cols-[minmax(5.5rem,1fr)_minmax(5rem,8rem)_1.25rem] items-center gap-2 rounded-md border px-2 py-1.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-hidden',
						checked
							? 'border-ring bg-accent text-accent-foreground'
							: 'border-input bg-background hover:bg-accent'
					)}
				>
					<span class="min-w-0">
						<span class="block truncate text-xs font-medium" title={p.label}>{p.label}</span>
					</span>
					<span class="min-w-0 space-y-1">
						<span
							data-testid={`palette-${p.id}-swatches`}
							class="grid h-3 overflow-hidden rounded-sm border"
							style={`grid-template-columns: repeat(${swatches.length}, minmax(0, 1fr));`}
						>
							<PaletteSwatches colors={swatches} keyPrefix={`${p.id}-`} />
						</span>
						<span
							class="text-muted-foreground flex justify-between text-[9px] leading-none max-sm:hidden"
						>
							<span>{m.legend_low()}</span>
							<span>{m.legend_high()}</span>
						</span>
					</span>
					<span class="flex h-4 w-4 items-center justify-center justify-self-end">
						{#if checked}<Check class="size-3.5" />{/if}
					</span>
				</button>
			{/snippet}
		</RadioGroup.Item>
	{/each}
</RadioGroup.Root>
