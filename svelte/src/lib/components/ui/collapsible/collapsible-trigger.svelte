<script lang="ts">
	// The panel header: a full-width button carrying the label and a chevron that
	// rotates to point at the state. Matches FamilyCard's existing affordance
	// (ChevronDown, -rotate-90 when closed) so the two collapsibles in the app read
	// the same way.
	import { Collapsible as CollapsiblePrimitive } from 'bits-ui';
	import { ChevronDown } from '@lucide/svelte';
	import { cn } from '$lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		open = false,
		class: className,
		children
	}: { open?: boolean; class?: string; children: Snippet } = $props();
</script>

<CollapsiblePrimitive.Trigger
	data-slot="collapsible-trigger"
	class={cn(
		'text-muted-foreground hover:text-foreground focus-visible:ring-ring/50 flex w-full cursor-pointer items-center gap-2 px-4 py-2.5 text-[11px] font-semibold tracking-wide uppercase select-none focus-visible:ring-2 focus-visible:outline-none',
		className
	)}
>
	<ChevronDown class={cn('size-3.5 shrink-0 transition-transform', !open && '-rotate-90')} />
	{@render children()}
</CollapsiblePrimitive.Trigger>
