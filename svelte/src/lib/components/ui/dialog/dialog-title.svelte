<script lang="ts">
	import { Dialog as DialogPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		class: className,
		children,
		...restProps
	}: { class?: string; children: Snippet; [key: string]: unknown } = $props();
</script>

<DialogPrimitive.Title
	data-slot="dialog-title"
	class={cn('pr-8 text-lg font-semibold tracking-tight', className)}
	{...restProps}
>
	{@render children()}
</DialogPrimitive.Title>
