<script lang="ts">
	import { AlertDialog as AlertDialogPrimitive } from 'bits-ui';
	import { cn } from '#lib/utils.js';
	import type { Snippet } from 'svelte';

	let {
		class: className,
		children,
		...restProps
	}: { class?: string; children: Snippet; [key: string]: unknown } = $props();
</script>

<AlertDialogPrimitive.Title
	data-slot="alert-dialog-title"
	class={cn('text-lg font-semibold tracking-tight', className)}
	{...restProps}
>
	{@render children()}
</AlertDialogPrimitive.Title>
