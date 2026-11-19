<script lang="ts">
	import { Popover as PopoverPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		align = 'center',
		sideOffset = 4,
		class: className,
		children,
		...restProps
	}: {
		align?: 'start' | 'center' | 'end';
		sideOffset?: number;
		class?: string;
		children: Snippet;
		[key: string]: unknown;
	} = $props();
</script>

<PopoverPrimitive.Portal>
	<PopoverPrimitive.Content
		{align}
		{sideOffset}
		data-slot="popover-content"
		class={cn(
			'bg-popover text-popover-foreground z-50 rounded-md border shadow-md outline-hidden',
			className
		)}
		{...restProps}
	>
		{@render children()}
	</PopoverPrimitive.Content>
</PopoverPrimitive.Portal>
