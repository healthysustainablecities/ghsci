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

<AlertDialogPrimitive.Description
	data-slot="alert-dialog-description"
	class={cn('text-muted-foreground text-sm', className)}
	{...restProps}
>
	{@render children()}
</AlertDialogPrimitive.Description>
