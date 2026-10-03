<script lang="ts">
	import { Command as CommandPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		class: className,
		children,
		...restProps
	}: { class?: string; children: Snippet; [key: string]: unknown } = $props();

	// Renders itself only while no items are mounted, which is what lets the
	// "nothing found" line sit outside `Command.List` — that element IS the
	// `role="listbox"`, and a bare paragraph inside it is not an option.
</script>

<CommandPrimitive.Empty
	data-slot="command-empty"
	class={cn('text-muted-foreground px-2 py-4 text-center text-xs', className)}
	{...restProps}
>
	{@render children()}
</CommandPrimitive.Empty>
