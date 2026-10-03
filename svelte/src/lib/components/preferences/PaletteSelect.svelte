<script lang="ts">
	import { Check } from '@lucide/svelte';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { PALETTES, paletteRamp } from '#lib/components/layers/palettes.js';
	import PaletteSwatches from '#lib/components/layers/PaletteSwatches.svelte';

	// `class` overrides the grid so a narrow host — the layer panel's styling
	// popover — can force a single column. The viewport breakpoints below are
	// meaningless inside a 256px popover.
	let { class: className }: { class?: string } = $props();

	const selected = $derived(prefsStore.prefs.palette);
	const classes = $derived(prefsStore.prefs.classification.classes);
</script>

<div
	role="radiogroup"
	aria-label="Choropleth palette"
	class={className ?? 'grid gap-1.5 sm:grid-cols-2 xl:grid-cols-3'}
>
	{#each PALETTES as p (p.id)}
		{@const active = selected === p.id}
		{@const swatches = paletteRamp(p.id, classes)}
		<button
			type="button"
			role="radio"
			aria-checked={active}
			data-testid={`palette-${p.id}`}
			class={`grid w-full grid-cols-[minmax(5.5rem,1fr)_minmax(5rem,8rem)_1.25rem] items-center gap-2 rounded-md border px-2 py-1.5 text-left transition-colors ${
				active
					? 'border-ring bg-accent text-accent-foreground'
					: 'border-input bg-background hover:bg-accent'
			}`}
			onclick={() => prefsStore.setPalette(p.id)}
		>
			<span class="min-w-0">
				<span class="block truncate text-xs font-medium">{p.label}</span>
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
					<span>Low</span>
					<span>High</span>
				</span>
			</span>
			<span class="flex h-4 w-4 items-center justify-center justify-self-end">
				{#if active}<Check class="size-3.5" />{/if}
			</span>
		</button>
	{/each}
</div>
