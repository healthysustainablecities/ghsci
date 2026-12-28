<script lang="ts">
	import { Clock, TriangleAlert } from '@lucide/svelte';
	import type { HTMLAttributes } from 'svelte/elements';
	import { cn } from '#lib/utils.js';

	// A line said over a map. The map stays usable around it: only its button takes the
	// pointer. The caller places it.
	let {
		tone = 'plain',
		message,
		actionLabel,
		onAction,
		class: className,
		...rest
	}: HTMLAttributes<HTMLDivElement> & {
		/** `waiting` will pass by itself; `error` is announced at once. */
		tone?: 'plain' | 'waiting' | 'warning' | 'error';
		message: string;
		actionLabel?: string;
		onAction?: () => void;
	} = $props();
</script>

<div
	data-slot="map-notice"
	role={tone === 'error' ? 'alert' : 'status'}
	class={cn(
		'bg-card/95 text-card-foreground pointer-events-none flex w-fit max-w-md items-center gap-2 rounded-lg border px-3 py-1.5 text-sm shadow-md backdrop-blur',
		className
	)}
	{...rest}
>
	{#if tone === 'waiting'}
		<Clock class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
	{:else if tone !== 'plain'}
		<TriangleAlert
			class={cn(
				'size-4 shrink-0',
				tone === 'error' ? 'text-destructive' : 'text-attention-foreground'
			)}
			aria-hidden="true"
		/>
	{/if}
	<span class="min-w-0">{message}</span>
	{#if actionLabel && onAction}
		<button
			type="button"
			class="focus-visible:ring-ring touch-area pointer-events-auto shrink-0 rounded font-medium underline underline-offset-2 outline-hidden focus-visible:ring-2"
			onclick={onAction}
		>
			{actionLabel}
		</button>
	{/if}
</div>
