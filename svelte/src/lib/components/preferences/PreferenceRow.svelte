<script lang="ts">
	import type { Snippet } from 'svelte';

	let {
		label,
		description,
		children
	}: {
		label: string;
		description?: string;
		children: Snippet;
	} = $props();
</script>

<div class="space-y-3">
	<div class="space-y-1">
		<div class="text-sm font-medium">{label}</div>
		{#if description}
			<p class="text-muted-foreground text-sm">{description}</p>
		{/if}
	</div>
	<div class="min-w-0">
		{@render children()}
	</div>
</div>
