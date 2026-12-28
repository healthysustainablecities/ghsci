<script module lang="ts">
	import type { BadgeVariant } from '#lib/components/ui/badge/badge.svelte';

	export type Choice<V extends string> = {
		value: V;
		label: string;
		badge?: string;
		badgeVariant?: BadgeVariant;
		description?: string;
	};
</script>

<script lang="ts" generics="T extends string">
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import { cn } from '#lib/utils.js';

	// One-of-N settings choices that need explaining: a radio group (a dropdown would
	// hide the explanations) where each choice carries its own name, badge and
	// description, announced as the radio's name and description. Selected = border +
	// dot, so it survives forced colours.

	let {
		value,
		onValueChange,
		choices,
		labelledby,
		describedby
	}: {
		value: T;
		onValueChange: (value: T) => void;
		choices: Choice<T>[];
		labelledby: string;
		describedby?: string;
	} = $props();

	const uid = $props.id();
</script>

<RadioGroup.Root
	{value}
	onValueChange={(v) => onValueChange(v as T)}
	aria-labelledby={labelledby}
	aria-describedby={describedby}
	class="grid gap-2"
>
	{#each choices as choice (choice.value)}
		<RadioGroup.Item value={choice.value}>
			{#snippet child({ props, checked })}
				<button
					{...props}
					aria-labelledby="{uid}-{choice.value}-name"
					aria-describedby={choice.description ? `${uid}-${choice.value}-desc` : undefined}
					class={cn(
						'focus-visible:ring-ring flex w-full items-start gap-3 rounded-lg border p-3 text-left transition-colors focus-visible:ring-2 focus-visible:outline-hidden',
						checked ? 'border-primary bg-primary/5' : 'hover:bg-muted/50'
					)}
				>
					<span
						aria-hidden="true"
						class={cn(
							'mt-0.5 flex size-4 shrink-0 items-center justify-center rounded-full border',
							checked ? 'border-primary' : 'border-input'
						)}
					>
						{#if checked}
							<span class="bg-primary size-2 rounded-full"></span>
						{/if}
					</span>
					<span class="min-w-0 space-y-1">
						<span id="{uid}-{choice.value}-name" class="flex flex-wrap items-center gap-2">
							<span class="text-sm font-medium">{choice.label}</span>
							{#if choice.badge}
								<Badge variant={choice.badgeVariant ?? 'outline'}>{choice.badge}</Badge>
							{/if}
						</span>
						{#if choice.description}
							<span id="{uid}-{choice.value}-desc" class="text-muted-foreground block text-sm">
								{choice.description}
							</span>
						{/if}
					</span>
				</button>
			{/snippet}
		</RadioGroup.Item>
	{/each}
</RadioGroup.Root>
