<script lang="ts">
	import type { HTMLAttributes } from 'svelte/elements';
	import { cn } from '#lib/utils.js';

	// Why a field was refused, under it. Its `id` goes in the field's `aria-describedby`.
	let {
		message,
		class: className,
		...rest
	}: HTMLAttributes<HTMLParagraphElement> & {
		message: string | null | undefined | false;
	} = $props();
</script>

{#if message}
	<p role="alert" class={cn('text-destructive text-sm', className)} {...rest}>{message}</p>
{/if}
