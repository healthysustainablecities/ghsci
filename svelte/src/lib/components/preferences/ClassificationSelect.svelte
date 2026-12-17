<script lang="ts">
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import { prefsStore } from '#lib/stores/preferences.svelte.js';
	import { MIN_CLASSES, MAX_CLASSES, type ClassMethod } from '#lib/choropleth/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';

	// Radio groups (bits-ui): one tab stop per group, arrow keys move AND select,
	// as WAI-ARIA radios do. Selection following focus repaints the map on each
	// arrow press, which a value raster does as a paint change, at no fetch cost.
	const METHODS: { id: ClassMethod; label: string; hint: string }[] = [
		{ id: 'quantile', label: m.classify_quantile(), hint: m.classify_quantile_hint() },
		{ id: 'equal', label: m.classify_equal(), hint: m.classify_equal_hint() },
		{ id: 'natural', label: m.classify_natural(), hint: m.classify_natural_hint() }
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
		aria-label={m.classify_method()}
		class="grid gap-1 rounded-md border p-1 sm:grid-cols-3"
	>
		{#each METHODS as option (option.id)}
			<RadioGroup.Item value={option.id}>
				{#snippet child({ props, checked })}
					<button
						{...props}
						data-testid={`classify-method-${option.id}`}
						class={cn(
							'focus-visible:ring-ring grid gap-0.5 rounded-sm px-2 py-1.5 text-left transition-colors focus-visible:ring-2 focus-visible:outline-hidden',
							checked ? 'bg-accent text-accent-foreground' : 'hover:bg-accent'
						)}
					>
						<span class="truncate text-xs font-medium">{option.label}</span>
						<span class="text-muted-foreground truncate text-2xs">{option.hint}</span>
					</button>
				{/snippet}
			</RadioGroup.Item>
		{/each}
	</RadioGroup.Root>

	<div class="space-y-2">
		<div class="flex items-center justify-between gap-3">
			<span class="text-xs font-medium">{m.classify_classes()}</span>
			<span class="text-muted-foreground text-xs">{m.classify_colors({ count: classes })}</span>
		</div>
		<RadioGroup.Root
			value={String(classes)}
			onValueChange={(value) => prefsStore.setClassification({ classes: Number(value) })}
			orientation="horizontal"
			aria-label={m.classify_count()}
			class="grid grid-cols-7 gap-1"
		>
			{#each counts as c (c)}
				<RadioGroup.Item value={String(c)}>
					{#snippet child({ props, checked })}
						<button
							{...props}
							data-testid={`classify-classes-${c}`}
							class={cn(
								'focus-visible:ring-ring h-7 rounded-md border text-xs tabular-nums transition-colors focus-visible:ring-2 focus-visible:outline-hidden',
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
