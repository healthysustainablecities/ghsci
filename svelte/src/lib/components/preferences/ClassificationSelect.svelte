<script lang="ts">
	import { prefsStore } from '$lib/stores/preferences.svelte';
	import { MIN_CLASSES, MAX_CLASSES, type ClassMethod } from '$lib/choropleth';

	const METHODS: { id: ClassMethod; label: string; hint: string }[] = [
		{ id: 'quantile', label: 'Quantile', hint: 'Balanced counts' },
		{ id: 'equal', label: 'Equal interval', hint: 'Even ranges' },
		{ id: 'natural', label: 'Natural breaks', hint: 'Data clusters' }
	];

	const method = $derived(prefsStore.prefs.classification.method);
	const classes = $derived(prefsStore.prefs.classification.classes);
	const counts = Array.from({ length: MAX_CLASSES - MIN_CLASSES + 1 }, (_, i) => MIN_CLASSES + i);
</script>

<div class="grid gap-3 xl:grid-cols-[minmax(0,1fr)_240px] xl:items-start">
	<div
		role="radiogroup"
		aria-label="Classification method"
		class="grid gap-1 rounded-md border p-1 sm:grid-cols-3"
	>
		{#each METHODS as m (m.id)}
			{@const active = method === m.id}
			<button
				type="button"
				role="radio"
				aria-checked={active}
				data-testid={`classify-method-${m.id}`}
				class={`grid gap-0.5 rounded-sm px-2 py-1.5 text-left transition-colors ${
					active ? 'bg-accent text-accent-foreground' : 'hover:bg-muted/70'
				}`}
				onclick={() => prefsStore.setClassification({ method: m.id })}
			>
				<span class="truncate text-xs font-medium">{m.label}</span>
				<span class="text-muted-foreground truncate text-[11px]">{m.hint}</span>
			</button>
		{/each}
	</div>

	<div class="space-y-2">
		<div class="flex items-center justify-between gap-3">
			<span class="text-xs font-medium">Classes</span>
			<span class="text-muted-foreground text-xs">{classes} colors</span>
		</div>
		<div class="grid grid-cols-7 gap-1" role="radiogroup" aria-label="Number of classes">
			{#each counts as c (c)}
				{@const active = classes === c}
				<button
					type="button"
					role="radio"
					aria-checked={active}
					data-testid={`classify-classes-${c}`}
					class={`h-7 rounded-md border text-xs tabular-nums transition-colors ${
						active
							? 'border-ring bg-accent text-accent-foreground'
							: 'border-input hover:bg-muted/70'
					}`}
					onclick={() => prefsStore.setClassification({ classes: c })}
				>
					{c}
				</button>
			{/each}
		</div>
	</div>
</div>
