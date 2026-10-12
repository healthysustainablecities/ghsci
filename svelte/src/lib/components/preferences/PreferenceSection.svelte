<script lang="ts">
	import type { Snippet } from 'svelte';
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

<section
	class={cn('bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm', className)}
>
	{#if title}
		<div>
			<h2 class="text-sm font-semibold">{title}</h2>
			{#if description}
				<p class="text-muted-foreground mt-1 max-w-2xl text-sm">{description}</p>
			{/if}
		</div>
	{/if}
	<div class="space-y-3">
		{@render children()}
	</div>
</section>
