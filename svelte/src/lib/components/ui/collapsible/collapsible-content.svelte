<script lang="ts">
	import { Collapsible as CollapsiblePrimitive } from 'bits-ui';
	import { cn } from '$lib/utils.js';
	import type { Snippet } from 'svelte';

	let { class: className, children }: { class?: string; children: Snippet } = $props();
</script>

<CollapsiblePrimitive.Content data-slot="collapsible-content" class={cn('min-w-0', className)}>
	{@render children()}
</CollapsiblePrimitive.Content>
