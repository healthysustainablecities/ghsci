<script lang="ts">
	import type { HTMLAttributes } from 'svelte/elements';
	import { cn } from '#lib/utils.js';

	// A titled group of a page: one border, radius, padding and shadow everywhere.
	let {
		as = 'section',
		class: className,
		children,
		...rest
	}: HTMLAttributes<HTMLElement> & { as?: 'section' | 'div' } = $props();
</script>

<svelte:element
	this={as}
	class={cn('bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm', className)}
	{...rest}
>
	{@render children?.()}
</svelte:element>
