<script lang="ts">
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { MIN_CLASSES, MAX_CLASSES, type ClassMethod } from '#lib/choropleth/index.js';
	import { cn } from '#lib/utils.js';

	// Radio groups (bits-ui): one tab stop per group, arrow keys move AND select,
	// as WAI-ARIA radios do. Selection following focus repaints the map on each
	// arrow press, which a baked metric does from its tiles at no fetch cost.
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
	<RadioGroup.Root
		value={method}
		onValueChange={(value) => prefsStore.setClassification({ method: value as ClassMethod })}
		orientation="horizontal"
		aria-label="Classification method"
		class="grid gap-1 rounded-md border p-1 sm:grid-cols-3"
	>
		{#each METHODS as m (m.id)}
			<RadioGroup.Item value={m.id}>
				{#snippet child({ props, checked })}
					<button
						{...props}
						data-testid={`classify-method-${m.id}`}
						class={cn(
							'focus-visible:ring-ring grid gap-0.5 rounded-sm px-2 py-1.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-none',
							checked ? 'bg-accent text-accent-foreground' : 'hover:bg-accent'
						)}
					>
						<span class="truncate text-xs font-medium">{m.label}</span>
						<span class="text-muted-foreground truncate text-[11px]">{m.hint}</span>
					</button>
				{/snippet}
			</RadioGroup.Item>
		{/each}
	</RadioGroup.Root>

	<div class="space-y-2">
		<div class="flex items-center justify-between gap-3">
			<span class="text-xs font-medium">Classes</span>
			<span class="text-muted-foreground text-xs">{classes} colors</span>
		</div>
		<RadioGroup.Root
			value={String(classes)}
			onValueChange={(value) => prefsStore.setClassification({ classes: Number(value) })}
			orientation="horizontal"
			aria-label="Number of classes"
			class="grid grid-cols-7 gap-1"
		>
			{#each counts as c (c)}
				<RadioGroup.Item value={String(c)}>
					{#snippet child({ props, checked })}
						<button
							{...props}
							data-testid={`classify-classes-${c}`}
							class={cn(
								'focus-visible:ring-ring h-7 rounded-md border text-xs tabular-nums transition-colors focus-visible:ring-2 focus-visible:outline-none',
								checked
									? 'border-ring bg-accent text-accent-foreground'
									: 'border-input hover:bg-accent'
							)}
						>
							{c}
						</button>
					{/snippet}
				</RadioGroup.Item>
			{/each}
		</RadioGroup.Root>
	</div>
</div>
