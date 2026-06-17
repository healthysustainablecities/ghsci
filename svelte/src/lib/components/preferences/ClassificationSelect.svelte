<script lang="ts">
	// Choropleth classification picker: the METHOD (how breaks are chosen) and the
	// CLASS COUNT. Writes straight to the preferences store, which persists to
	// localStorage and drives every choropleth (Explore + Results) live — classification
	// is computed client-side from the per-feature values, so changing it repaints
	// instantly with no apply / no server round-trip.
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { MIN_CLASSES, MAX_CLASSES, type ClassMethod } from '$lib/choropleth';
	import { Check } from '@lucide/svelte';

	const METHODS: { id: ClassMethod; label: string; hint: string }[] = [
		{ id: 'quantile', label: 'Quantile', hint: 'equal-count bins (balances the map)' },
		{ id: 'equal', label: 'Equal interval', hint: 'equal-width bins (follows the range)' },
		{ id: 'natural', label: 'Natural breaks', hint: 'ckmeans clusters (follows the data shape)' }
	];

	const method = $derived(prefsStore.prefs.classification.method);
	const classes = $derived(prefsStore.prefs.classification.classes);
	const counts = Array.from({ length: MAX_CLASSES - MIN_CLASSES + 1 }, (_, i) => MIN_CLASSES + i);
</script>

<div class="space-y-3">
	<div role="radiogroup" aria-label="Classification method" class="space-y-1">
		{#each METHODS as m (m.id)}
			{@const active = method === m.id}
			<button
				type="button"
				role="radio"
				aria-checked={active}
				data-testid={`classify-method-${m.id}`}
				class={`flex w-full items-center gap-3 rounded-lg border px-2.5 py-1.5 text-left text-sm ${
					active ? 'border-ring bg-accent' : 'hover:bg-muted border-transparent'
				}`}
				onclick={() => prefsStore.setClassification({ method: m.id })}
			>
				<span class="flex-1 truncate">
					{m.label}
					<span class="text-muted-foreground ml-1 text-xs">· {m.hint}</span>
				</span>
				{#if active}<Check class="text-foreground size-3.5 shrink-0" />{/if}
			</button>
		{/each}
	</div>

	<div class="flex items-center gap-2">
		<span class="text-muted-foreground text-xs">Classes</span>
		<div class="flex gap-1" role="radiogroup" aria-label="Number of classes">
			{#each counts as c (c)}
				{@const active = classes === c}
				<button
					type="button"
					role="radio"
					aria-checked={active}
					data-testid={`classify-classes-${c}`}
					class={`h-6 w-6 rounded border text-xs tabular-nums ${
						active ? 'border-ring bg-accent' : 'hover:bg-muted border-input'
					}`}
					onclick={() => prefsStore.setClassification({ classes: c })}
				>
					{c}
				</button>
			{/each}
		</div>
	</div>
</div>
