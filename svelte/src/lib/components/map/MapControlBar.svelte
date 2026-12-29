<script lang="ts">
	// The rounded bar at the top of the map: a control or a small chart on the
	// left, and a readout whose details open on hover (mouse) or tap. The caller
	// supplies every word.
	import type { Snippet } from 'svelte';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { cn } from '#lib/utils.js';

	let {
		slotName,
		children,
		readout,
		reading = false,
		widestReadout = '',
		details = null,
		detailsClass = 'w-72',
		class: className = ''
	}: {
		/** The bar's `data-slot`. */
		slotName: string;
		children: Snippet;
		/** Null: nothing read yet, a spinner. */
		readout: string | null;
		/** The next readout is on its way: this one is dimmed. */
		reading?: boolean;
		/** The widest the readout can read (e.g. "100.0 %"): its room is kept, so
		 *  the left side never resizes while the figure changes. */
		widestReadout?: string;
		/** Null: the readout is plain text. */
		details?: Snippet | null;
		detailsClass?: string;
		/** Placement overrides, merged over the default top-centre spot. */
		class?: string;
	} = $props();
</script>

<div
	data-slot={slotName}
	class={cn(
		'bg-card text-card-foreground absolute top-4 left-1/2 z-10 flex h-10 w-[26rem] -translate-x-1/2 items-center gap-3 rounded-full border px-4 text-sm whitespace-nowrap shadow-md max-sm:inset-x-2 max-sm:top-2 max-sm:w-auto max-sm:translate-x-0',
		className
	)}
>
	{@render children()}
	<span
		class="inline-grid justify-items-center border-l pl-3 tabular-nums"
		aria-busy={reading && readout !== null}
	>
		<!-- Drawn invisibly by CSS, so no text or screen-reader output. -->
		<span
			data-sizer={widestReadout}
			class="invisible font-medium [grid-area:1/1] before:content-[attr(data-sizer)]"
		></span>
		<span class={['[grid-area:1/1] transition-opacity', reading && 'dim-late']}>
			{#if readout === null}
				<Spinner class="text-muted-foreground" />
			{:else if details}
				<Popover.Root>
					<Popover.Trigger
						type="button"
						openOnHover
						openDelay={0}
						class="focus-visible:ring-ring phone:relative phone:min-w-11 phone:after:absolute phone:after:inset-x-0 phone:after:-inset-y-3.5 rounded font-medium underline decoration-dotted underline-offset-4 outline-hidden focus-visible:ring-2"
					>
						{readout}
					</Popover.Trigger>
					<Popover.Content sideOffset={8} class={cn('p-3 text-sm leading-relaxed', detailsClass)}>
						{@render details()}
					</Popover.Content>
				</Popover.Root>
			{:else}
				<!-- Nothing to explain: plain text, not a button that opens nothing. -->
				<span class="font-medium">{readout}</span>
			{/if}
		</span>
	</span>
</div>
