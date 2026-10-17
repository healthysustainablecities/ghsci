<script lang="ts">
	// The whole run on one card: time left in large type, the phases, the step
	// running now, and what can be done about it. One component in two
	// containers — the phone's bottom sheet and the top-bar capsule's popover —
	// so the run reads the same wherever it is opened.
	import type { Snippet } from 'svelte';
	import { Check, Square } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { SegmentedProgress } from '#lib/components/ui/segmented-progress/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { getLocale } from '#lib/paraglide/runtime.js';
	import { cn } from '#lib/utils.js';
	import RunNotifySwitch from './RunNotifySwitch.svelte';
	import type { RunView } from './runView';

	let {
		view,
		title,
		cancelLabel,
		cancelDisabled = false,
		onCancel,
		action,
		notify = false
	}: {
		view: RunView;
		/** The heading, e.g. the project's name. */
		title: Snippet;
		cancelLabel?: string;
		cancelDisabled?: boolean;
		onCancel?: () => void;
		/** The way onward: "All steps" in the Analysis sheet, "Open Analysis"
		 *  from the top bar. */
		action?: { label: string; run: () => void };
		/** Offer "Notify me when it finishes" (desktop only: see notify.svelte.ts). */
		notify?: boolean;
	} = $props();

	const startedAt = $derived(
		view.startedAt
			? new Date(view.startedAt).toLocaleTimeString(getLocale(), {
					hour: '2-digit',
					minute: '2-digit'
				})
			: null
	);
</script>

<div class="flex flex-col gap-3" data-testid="run-card">
	<div class="text-muted-foreground flex items-baseline gap-2 text-xs">
		<span class="min-w-0 truncate">{@render title()}</span>
		{#if startedAt}
			<span class="ml-auto shrink-0">{m.run_card_started({ time: startedAt })}</span>
		{/if}
	</div>
	<div>
		<p class="text-2xl font-semibold tracking-tight">{view.left || view.headline}</p>
		<p class="text-muted-foreground mt-0.5 text-sm tabular-nums">
			{[view.percentText, view.elapsed && m.run_elapsed({ time: view.elapsed })]
				.filter(Boolean)
				.join(' · ')}
		</p>
	</div>
	<SegmentedProgress
		class="[&>div]:h-2"
		segments={view.segments}
		value={view.percent}
		valueText={view.valueText}
		label={m.run_progress_label()}
	/>
	<ul class="divide-y">
		{#each view.labels as label (label.key)}
			<li class="flex flex-col py-2.5">
				<div class="flex items-center gap-2.5 text-sm">
					{#if label.state === 'done'}
						<span
							class="bg-ok text-background flex size-[18px] shrink-0 items-center justify-center rounded-full"
						>
							<Check class="size-3" strokeWidth={3} aria-hidden="true" />
						</span>
					{:else if label.state === 'running'}
						<Spinner class="text-busy-foreground size-[18px]" aria-hidden="true" />
					{:else if label.state === 'stopped'}
						<span class="bg-destructive mx-[5px] size-2 shrink-0 rounded-full"></span>
					{:else}
						<span class="border-muted-foreground/40 mx-0.5 size-3.5 shrink-0 rounded-full border-2"
						></span>
					{/if}
					<span
						class={cn(
							label.state === 'running'
								? 'font-medium'
								: label.state === 'queued' && 'text-muted-foreground'
						)}
					>
						{label.name}
					</span>
					<span
						class={cn(
							'ml-auto text-xs tabular-nums',
							label.state === 'running' ? 'text-busy-foreground' : 'text-muted-foreground'
						)}
					>
						{label.meta}
					</span>
				</div>
				{#if label.state === 'running' && view.step}
					<p class="text-muted-foreground mt-1 pl-7 text-xs">{view.step}</p>
				{/if}
			</li>
		{/each}
	</ul>
	{#if notify}<RunNotifySwitch />{/if}
	{#if onCancel || action}
		<div class="flex gap-2">
			{#if onCancel}
				<Button
					variant="outline"
					class="h-11 flex-1 sm:h-9"
					disabled={cancelDisabled}
					onclick={onCancel}
				>
					<Square class="size-3.5" aria-hidden="true" />
					{cancelLabel}
				</Button>
			{/if}
			{#if action}
				<Button class="h-11 flex-1 sm:h-9" onclick={action.run}>{action.label}</Button>
			{/if}
		</div>
	{/if}
</div>
