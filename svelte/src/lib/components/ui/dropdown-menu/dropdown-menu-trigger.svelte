<script lang="ts">
	// The trigger IS a button (bits-ui renders one), so it takes `buttonVariants`
	// directly rather than wrapping a <Button> — nesting one button inside another
	// is invalid HTML and breaks the accessible name.
	import { DropdownMenu as DropdownMenuPrimitive } from 'bits-ui';
	import {
		buttonVariants,
		type ButtonSize,
		type ButtonVariant
	} from '#lib/components/ui/button/index.js';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		variant = 'ghost',
		size = 'icon-sm',
		class: className,
		children,
		...restProps
	}: {
		variant?: ButtonVariant;
		size?: ButtonSize;
		class?: string;
		children: Snippet;
		[key: string]: unknown;
	} = $props();
</script>

<DropdownMenuPrimitive.Trigger
	data-slot="dropdown-menu-trigger"
	class={cn(buttonVariants({ variant, size }), className)}
	{...restProps}
>
	{@render children()}
</DropdownMenuPrimitive.Trigger>
