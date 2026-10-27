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

<DialogPrimitive.Description
	data-slot="dialog-description"
	class={cn('text-muted-foreground -mt-3 text-sm', className)}
	{...restProps}
>
	{@render children()}
</DialogPrimitive.Description>
