<script lang="ts">
	import { Check, Palette } from '@lucide/svelte';
	import { Popover } from 'bits-ui';
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { PALETTES, paletteRamp } from './palettes';

	let { label = 'Change choropleth palette' }: { label?: string } = $props();
	let open = $state(false);

	const selected = $derived(prefsStore.prefs.palette);
	const classes = $derived(prefsStore.prefs.classification.classes);
	const activeSwatches = $derived(paletteRamp(selected, classes));

	function choose(id: string) {
		prefsStore.setPalette(id);
		open = false;
	}
</script>

<Popover.Root bind:open>
	<Popover.Trigger
		type="button"
		aria-label={label}
		title={label}
		class="focus-visible:ring-ring/60 grid size-6 shrink-0 grid-rows-[1fr_0.25rem] overflow-hidden rounded-md border border-white/35 bg-white/10 outline-none transition-colors hover:bg-white/15 focus-visible:ring-2"
	>
		<span class="flex items-center justify-center">
			<Palette class="size-3.5 text-white/80" />
		</span>
		<span
			class="grid"
			style={`grid-template-columns: repeat(${activeSwatches.length}, minmax(0, 1fr));`}
		>
			{#each activeSwatches as color, i (`active-${i}`)}
				<span style={`background:${color}`} aria-hidden="true"></span>
			{/each}
		</span>
	</Popover.Trigger>

	<Popover.Portal>
		<Popover.Content
			align="start"
			sideOffset={6}
			class="z-50 w-64 rounded-lg border border-white/15 bg-zinc-950/95 p-2 text-white shadow-xl shadow-black/30 outline-none backdrop-blur"
		>
			<div
				role="radiogroup"
				aria-label="Choropleth palette"
				class="grid max-h-[18rem] gap-1 overflow-y-auto"
			>
				{#each PALETTES as palette (palette.id)}
					{@const active = selected === palette.id}
					{@const swatches = paletteRamp(palette.id, classes)}
					<button
						type="button"
						role="radio"
						aria-checked={active}
						data-testid={`compact-palette-${palette.id}`}
						class={`grid grid-cols-[minmax(5rem,1fr)_minmax(5rem,7rem)_1rem] items-center gap-2 rounded-md px-2 py-1.5 text-left text-xs transition-colors ${
							active ? 'bg-white/14 text-white' : 'text-white/75 hover:bg-white/8 hover:text-white'
						}`}
						onclick={() => choose(palette.id)}
					>
						<span class="truncate font-medium">{palette.label}</span>
						<span
							class="grid h-3 overflow-hidden rounded-sm border border-white/20"
							style={`grid-template-columns: repeat(${swatches.length}, minmax(0, 1fr));`}
						>
							{#each swatches as color, i (`${palette.id}-${i}`)}
								<span style={`background:${color}`} aria-hidden="true"></span>
							{/each}
						</span>
						<span class="flex items-center justify-end">
							{#if active}<Check class="size-3.5" />{/if}
						</span>
					</button>
				{/each}
			</div>
		</Popover.Content>
	</Popover.Portal>
</Popover.Root>
