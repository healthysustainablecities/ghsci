<script lang="ts" module>
	import type { HTMLAttributes } from 'svelte/elements';
	import { cn, type WithElementRef } from '#lib/utils.js';

	/** Most waits are over before this, and then nothing is said at all. The same as the
	 *  delay of `.appear-late` in app.css. */
	const APPEAR_MS = 500;
	/** What has appeared over content stays at least this long, so that it never blinks. */
	const STAY_MS = 400;
	/** One wait that follows another this closely goes on from it: opening a project, then
	 *  its map, is one message that changes, not two with a gap between them. */
	const FOLLOWS_MS = 200;
	/** When a loading message was last in view. */
	let lastSeen = -Infinity;

	type LoadingStateProps = WithElementRef<HTMLAttributes<HTMLElement>> & {
		/** What is loading (e.g. "Loading results…"). */
		message: string;
		/** `page` fills its container, for a page on its way. `inline` is a row in a list,
		 *  a card or a panel. `over` lies over content that stays in view (its container is
		 *  positioned): it fades the content and has a ground of its own. */
		size?: 'page' | 'inline' | 'over';
		/** `over` only, which is always mounted, so that it can leave in its own time. */
		loading?: boolean;
		/** `over` only: the room, in pixels, that something else covers at each side. */
		covered?: { top?: number; right?: number; bottom?: number; left?: number };
	};
</script>

<script lang="ts">
	import type { TransitionConfig } from 'svelte/transition';
	import { Spinner } from '#lib/components/ui/spinner/index.js';

	let {
		ref = $bindable(null),
		message,
		size = 'page',
		loading = true,
		covered = {},
		class: className,
		...restProps
	}: LoadingStateProps = $props();

	let since = 0;

	function timed(node: HTMLElement) {
		since = performance.now();
		if (since - lastSeen < FOLLOWS_MS) {
			node.style.animation = 'none';
			since -= APPEAR_MS;
		}
		return () => {
			if (performance.now() - since >= APPEAR_MS) lastSeen = performance.now();
		};
	}

	/** Gone at once if it was never seen; else once it has been in view long enough. */
	const leave: (node: Element) => TransitionConfig = () => {
		const seen = performance.now() - since - APPEAR_MS;
		if (seen < 0) return { duration: 0 };
		return {
			delay: Math.max(0, STAY_MS - seen),
			duration: 150,
			css: (t) => `opacity: ${t}`
		};
	};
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
		{@attach timed}
		{...restProps}
	>
		<Spinner class="text-busy size-3.5 shrink-0" aria-hidden="true" />
		{message}
	</p>
{:else if size === 'over'}
	<!-- No z-index on the wrapper: the fade goes under the map's controls (z-10), and the
	     message over everything. -->
	<div
		bind:this={ref}
		data-slot="loading-state"
		role="status"
		aria-live="polite"
		class={cn('pointer-events-none absolute inset-0', className)}
		{...restProps}
	>
		{#if loading}
			<div class="appear-late bg-background/50 absolute inset-0 z-5" out:leave></div>
			<div
				class="appear-late absolute inset-0 z-20 flex items-center justify-center"
				style:padding={[covered.top, covered.right, covered.bottom, covered.left]
					.map((px = 16) => `${px}px`)
					.join(' ')}
				{@attach timed}
				out:leave
			>
				<p
					class="bg-card text-card-foreground flex max-w-full items-center gap-2.5 rounded-full border py-2 pr-4 pl-3 text-sm font-medium shadow-lg"
				>
					<Spinner class="text-busy shrink-0" aria-hidden="true" />
					<span class="truncate">{message}</span>
				</p>
			</div>
		{/if}
	</div>
{:else}
	<div
		bind:this={ref}
		data-slot="loading-state"
		role="status"
		aria-live="polite"
		class={cn(
			'appear-late flex h-full flex-col items-center justify-center gap-2 text-center text-sm',
			className
		)}
		{@attach timed}
		{...restProps}
	>
		<Spinner class="text-busy size-5" aria-hidden="true" />
		<p class="text-foreground font-medium">{message}</p>
	</div>
{/if}
