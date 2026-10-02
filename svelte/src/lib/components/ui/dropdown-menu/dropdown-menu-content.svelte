<script lang="ts">
	// Portalled, so a menu opened from the last row of a table inside an
	// `overflow-x-auto` wrapper is not clipped by it — the reason a row-actions
	// menu needs a portal at all.
	import { DropdownMenu as DropdownMenuPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		side = 'bottom',
		align = 'end',
		sideOffset = 4,
		class: className,
		children
	}: {
		side?: 'top' | 'right' | 'bottom' | 'left';
		align?: 'start' | 'center' | 'end';
		sideOffset?: number;
		class?: string;
		children: Snippet;
	} = $props();
</script>

<DropdownMenuPrimitive.Portal>
	<DropdownMenuPrimitive.Content
		{side}
		{align}
		{sideOffset}
		data-slot="dropdown-menu-content"
		class={cn(
			'bg-popover text-popover-foreground z-50 max-h-(--bits-dropdown-menu-content-available-height) min-w-40 overflow-x-hidden overflow-y-auto rounded-md border p-1 shadow-md',
			className
		)}
	>
		{@render children()}
	</DropdownMenuPrimitive.Content>
</DropdownMenuPrimitive.Portal>
