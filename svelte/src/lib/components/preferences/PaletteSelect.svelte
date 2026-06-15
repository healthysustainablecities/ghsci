<script lang="ts">
	// The choropleth palette picker: a radio list of the offered palettes, each row
	// showing the palette name + a gradient preview of its ramp so they can be
	// compared at a glance. Writes straight to the preferences store, which persists
	// to localStorage and drives every choropleth (Explore + Results) live.
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { PALETTES } from '$lib/components/explore/palettes';
	import { Check } from '@lucide/svelte';

	const selected = $derived(prefsStore.prefs.palette);
</script>

<div role="radiogroup" aria-label="Choropleth palette" class="space-y-1">
	{#each PALETTES as p (p.id)}
		{@const active = selected === p.id}
		<button
			type="button"
			role="radio"
			aria-checked={active}
			data-testid={`palette-${p.id}`}
			class={`flex w-full items-center gap-3 rounded-lg border px-2.5 py-1.5 text-left text-sm ${
				active ? 'border-ring bg-accent' : 'hover:bg-muted border-transparent'
			}`}
			onclick={() => prefsStore.setPalette(p.id)}
		>
			<span
				class="h-3 w-20 shrink-0 rounded-sm border"
				style={`background:linear-gradient(to right, ${p.ramp.join(',')})`}
			></span>
			<span class="flex-1 truncate">{p.label}</span>
			{#if active}<Check class="text-foreground size-3.5 shrink-0" />{/if}
		</button>
	{/each}
</div>
