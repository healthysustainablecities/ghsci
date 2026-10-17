<script lang="ts">
	// The workflow bar while a run is going: what is happening, the step running
	// now, the time left, Cancel — over one track for the whole run, each phase as
	// wide as it took last time. On a phone the same facts fit two lines and the
	// rest opens in a sheet.
	import { Bell, BellRing, ChevronDown, PanelRight, Square } from '@lucide/svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import { Button } from '#lib/components/ui/button/index.js';
	import { SegmentedProgress } from '#lib/components/ui/segmented-progress/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';
	import { runNotify } from '#lib/workflow/notify.svelte.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import type { RunView } from './runView';

	let {
		view,
		projectName,
		cancelLabel,
		cancelDisabled = false,
		onCancel,
		detailsOpen = false,
		onDetailsToggle
	}: {
		view: RunView;
		projectName: string;
		cancelLabel?: string;
		cancelDisabled?: boolean;
		onCancel?: () => void;
		detailsOpen?: boolean;
		onDetailsToggle: () => void;
	} = $props();

	// The page's own breakpoint: the analysis rail moves to a bottom sheet at the
	// same width.
	const wide = new MediaQuery('min-width: 40rem', true);
	let sheetOpen = $state(false);
</script>

{#snippet track(labels: boolean)}
	<SegmentedProgress
		segments={view.segments}
		value={view.percent}
		valueText={view.valueText}
		label={m.run_progress_label()}
	/>
	{#if labels}
		<div class="flex gap-1" aria-hidden="true">
			{#each view.labels as label, index (label.key)}
				<span
					class={cn(
						'flex min-w-0 basis-0 items-center gap-1 truncate text-xs',
						label.state === 'done' && 'text-ok-foreground',
						label.state === 'running' && 'text-busy-foreground',
						(label.state === 'queued' || label.state === 'stopped') && 'text-muted-foreground'
					)}
					style:flex-grow={view.segments[index]?.weight ?? 1}
				>
					<span class="truncate font-medium">{label.name}</span>
					{#if label.meta}<span class="shrink-0 tabular-nums opacity-80">· {label.meta}</span>{/if}
				</span>
			{/each}
		</div>
	{/if}
{/snippet}

<section
	class="border-border bg-card flex shrink-0 flex-col gap-2 border-b px-3 pt-1.5 pb-2.5 sm:px-4 sm:pt-2.5"
	aria-label={m.run_progress_label()}
	data-testid="workflow-status-bar"
	data-tour={TOUR_ANCHORS.workflow}
>
	{#if wide.current}
		<div class="flex min-h-8 items-center gap-2.5">
			<Spinner class="text-busy-foreground size-4" aria-hidden="true" />
			<span class="text-[15px] font-semibold whitespace-nowrap">{view.headline}</span>
			{#if view.step}
				<span class="text-muted-foreground min-w-0 truncate text-sm">{view.step}</span>
			{/if}
			<span class="text-muted-foreground ml-auto text-sm whitespace-nowrap tabular-nums">
				{view.elapsed ? m.run_elapsed({ time: view.elapsed }) : ''}
			</span>
			{#if view.left}
				<span class="bg-border h-4 w-px shrink-0" aria-hidden="true"></span>
				<span class="text-sm font-semibold whitespace-nowrap tabular-nums">{view.left}</span>
			{/if}
			{#if onCancel}
				<Button variant="outline" disabled={cancelDisabled} onclick={onCancel}>
					<Square class="size-3" aria-hidden="true" />
					{cancelLabel}
				</Button>
			{/if}
			{#if runNotify.supported}
				<Button
					variant="ghost"
					size="icon"
					aria-label={m.run_notify()}
					title={m.run_notify()}
					aria-pressed={runNotify.on}
					onclick={() => void runNotify.set(!runNotify.on)}
				>
					{#if runNotify.on}
						<BellRing class="text-busy-foreground size-4" aria-hidden="true" />
					{:else}
						<Bell class="size-4" aria-hidden="true" />
					{/if}
				</Button>
			{/if}
			<Button
				variant="ghost"
				aria-expanded={detailsOpen}
				aria-controls="workflow-inspector"
				onclick={onDetailsToggle}
			>
				<PanelRight class="size-4" aria-hidden="true" />
				{detailsOpen ? 'Hide details' : 'Details'}
			</Button>
		</div>
		{@render track(true)}
	{:else}
		<div class="flex items-center gap-2">
			<button
				type="button"
				aria-haspopup="dialog"
				aria-expanded={sheetOpen}
				onclick={() => (sheetOpen = true)}
				class="flex min-h-11 min-w-0 flex-1 items-center gap-2.5 text-left outline-none focus-visible:ring-2 focus-visible:ring-ring rounded-md"
				aria-label={`${[view.headline, view.left].filter(Boolean).join(', ')}. ${m.run_show()}`}
			>
				<Spinner class="text-busy-foreground size-4" aria-hidden="true" />
				<span class="flex min-w-0 flex-col">
					<span class="truncate text-sm font-semibold">{view.headline}</span>
					<span class="text-muted-foreground truncate text-xs tabular-nums">
						{[view.stepShort, view.elapsed].filter(Boolean).join(' · ')}
					</span>
				</span>
				<span class="ml-auto text-sm font-semibold whitespace-nowrap tabular-nums"
					>{view.leftShort}</span
				>
				<ChevronDown class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
			</button>
			{#if onCancel}
				<Button
					variant="outline"
					size="icon-lg"
					class="relative after:absolute after:-inset-1 after:content-['']"
					aria-label={cancelLabel}
					disabled={cancelDisabled}
					onclick={onCancel}
				>
					<Square class="size-4" aria-hidden="true" />
				</Button>
			{/if}
		</div>
		{@render track(false)}
		{#if sheetOpen}
			<DeferredComponent
				load={() => import('./RunSheet.svelte')}
				failureTitle="The run's details failed to load"
				props={{
					view,
					heading: [projectName, m.run_card_title()].filter(Boolean).join(' · '),
					cancelLabel,
					cancelDisabled,
					onCancel,
					action: {
						label: m.run_all_steps(),
						run: () => {
							sheetOpen = false;
							if (!detailsOpen) onDetailsToggle();
						}
					},
					onClose: () => (sheetOpen = false)
				}}
			>
				{#snippet pending()}{/snippet}
			</DeferredComponent>
		{/if}
	{/if}
</section>
