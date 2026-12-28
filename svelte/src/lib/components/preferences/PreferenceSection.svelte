<script lang="ts">
	import type { Snippet } from 'svelte';
	import { Card } from '#lib/components/ui/card/index.js';
	import { cn } from '#lib/utils.js';

	let {
		title,
		description,
		class: className,
		children
	}: {
		/** Absent for a page's only card, which the page header already names. */
		title?: string;
		description?: string;
		class?: string;
		children: Snippet;
	} = $props();
</script>

<Card class={cn('max-w-2xl', className)}>
	{#if title}
		<div>
			<h2 class="text-sm font-semibold">{title}</h2>
			{#if description}
				<p class="text-muted-foreground mt-1 text-sm">{description}</p>
			{/if}
		</div>
	{/if}
	<div class="space-y-3">
		{@render children()}
	</div>
</Card>
