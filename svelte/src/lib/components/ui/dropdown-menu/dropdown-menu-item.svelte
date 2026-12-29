<script lang="ts">
	import { DropdownMenu as DropdownMenuPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		variant = 'default',
		disabled = false,
		onSelect,
		closeOnSelect,
		title,
		href,
		'aria-current': ariaCurrent,
		class: className,
		children
	}: {
		/** `destructive` is the shadcn convention for an item that removes
		 *  something. It is a colour, not a guard — the confirmation is. */
		variant?: 'default' | 'destructive';
		disabled?: boolean;
		onSelect?: () => void;
		/** False for a step the reader may take again, such as a zoom. */
		closeOnSelect?: boolean;
		title?: string;
		/** A link, which the keyboard and the menu treat as an item. */
		href?: string;
		'aria-current'?: 'page';
		class?: string;
		children: Snippet;
	} = $props();
</script>

<DropdownMenuPrimitive.Item
	{disabled}
	{onSelect}
	{closeOnSelect}
	{title}
	aria-current={ariaCurrent}
	data-slot="dropdown-menu-item"
	data-variant={variant}
	class={cn(
		"focus:bg-accent focus:text-accent-foreground relative flex cursor-default items-center gap-2 rounded-sm px-2 py-1.5 text-sm outline-hidden select-none pointer-coarse:min-h-11 data-[disabled]:pointer-events-none data-[disabled]:opacity-50 [&>svg]:pointer-events-none [&>svg]:shrink-0 [&>svg:not([class*='size-'])]:size-4",
		'data-[variant=destructive]:text-destructive data-[variant=destructive]:focus:bg-destructive/10',
		className
	)}
>
	{#snippet child({ props })}
		<svelte:element this={href ? 'a' : 'div'} {...props} {href}>
			{@render children()}
		</svelte:element>
	{/snippet}
</DropdownMenuPrimitive.Item>
