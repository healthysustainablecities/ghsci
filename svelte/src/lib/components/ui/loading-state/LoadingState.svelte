<script lang="ts" module>
	import type { HTMLAttributes } from 'svelte/elements';
	import { cn, type WithElementRef } from '#lib/utils.js';

	type LoadingStateProps = WithElementRef<HTMLAttributes<HTMLElement>> & {
		/** Primary status line (e.g. "Loading results…"). */
		message: string;
		/** Optional secondary line shown under the message (page size only). */
		description?: string;
		/** `page` fills its container (centered) for full-route loads; `inline` is a
		 *  compact left-aligned row for in-flow loads. */
		size?: 'page' | 'inline';
	};
</script>

<script lang="ts">
	import { Spinner } from '#lib/components/ui/spinner/index.js';

	let {
		ref = $bindable(null),
		message,
		description = '',
		size = 'page',
		class: className,
		...restProps
	}: LoadingStateProps = $props();
</script>

<!-- The wrapper owns the live region; the spinner is decorative (aria-hidden) so the
     message is the announced content and never pollutes a parent's accessible name. -->
{#if size === 'inline'}
	<p
		bind:this={ref}
		data-slot="loading-state"
		role="status"
		aria-live="polite"
		class={cn('appear-late text-muted-foreground flex items-center gap-2 text-sm', className)}
		{...restProps}
	>
		<Spinner class="size-3.5" aria-hidden="true" />
		{message}
	</p>
{:else}
	<div
		bind:this={ref}
		data-slot="loading-state"
		role="status"
		aria-live="polite"
		class={cn(
			'appear-late text-muted-foreground flex h-full flex-col items-center justify-center gap-2 text-center text-sm',
			className
		)}
		{...restProps}
	>
		<Spinner class="size-4" aria-hidden="true" />
		<p class="text-foreground font-medium">{message}</p>
		{#if description}
			<p class="text-muted-foreground text-xs">{description}</p>
		{/if}
	</div>
{/if}
