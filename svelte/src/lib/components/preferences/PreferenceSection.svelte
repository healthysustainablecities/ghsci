<script lang="ts">
	import type { Snippet } from 'svelte';

	let {
		title,
		description,
		children
	}: {
		title: string;
		description?: string;
		children: Snippet;
	} = $props();
</script>

<section class="bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm">
	<div>
		<h3 class="text-sm font-semibold">{title}</h3>
		{#if description}
			<p class="text-muted-foreground mt-1 max-w-2xl text-sm">{description}</p>
		{/if}
	</div>
	<div class="space-y-3">
		{@render children()}
	</div>
</section>
