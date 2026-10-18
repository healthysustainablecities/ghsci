<script lang="ts">
	// The run, followable from pages that do not show it themselves: a ring that
	// fills with the run, the phase, and the time left. It opens the same run card
	// the Analysis page's phone sheet shows — in a popover here, a sheet on a
	// phone. The card loads on first open: this lives in every page's top bar.
	import { MediaQuery } from 'svelte/reactivity';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { runView } from '#lib/components/workflow/runView.js';
	import * as m from '#lib/paraglide/messages.js';
	import { workflowActivity } from '#lib/workflow/activity.svelte.js';
	import { clock } from '#lib/workflow/clock.svelte.js';

	let {
		projectName = '',
		onOpenAnalysis,
		...rest
	}: {
		projectName?: string;
		onOpenAnalysis: () => void;
		[key: string]: unknown;
	} = $props();

	// The run in the same words the Analysis strip uses. The summary poll has
	// counts, not task rows, so the card names the step by number only.
	const current = $derived.by(() => {
		const progress = workflowActivity.progress;
		if (!progress) return null;
		const phases = (workflowActivity.state?.phases ?? []).map((phase) => ({
			key: phase.phase_key,
			startedAt: phase.started_at,
			completedAt: phase.completed_at,
			tasksTotal: phase.tasks_total,
			tasksSucceeded: phase.tasks_succeeded
		}));
		return runView(progress, phases, clock.now);
	});
	const wide = new MediaQuery('min-width: 40rem', true);
	let open = $state(false);
	const heading = $derived([projectName, m.run_card_title()].filter(Boolean).join(' · '));
	const action = {
		label: m.run_open_analysis(),
		run: () => {
			open = false;
			onOpenAnalysis();
		}
	};
	// A phone's top bar has room for the ring alone; its label carries the rest.
	const trigger = $derived(
		'border-border bg-card hover:bg-accent focus-visible:ring-ring relative inline-flex h-8 items-center gap-2 rounded-full border text-sm outline-none after:absolute after:-inset-1.5 focus-visible:ring-2 ' +
			(wide.current ? 'pr-3 pl-1.5' : 'w-8 justify-center')
	);
</script>

{#if current}
	{@const view = current}
	{@const label = `${[view.headline, view.left && view.valueText].filter(Boolean).join(', ')}. ${m.run_show()}`}

	{#snippet face()}
		{#if view.percent === null}
			<Spinner class="text-busy-foreground size-5" aria-hidden="true" />
		{:else}
			<span
				class="relative size-5 shrink-0 rounded-full"
				style:background="conic-gradient(var(--busy) {view.percent * 3.6}deg, color-mix(in oklab,
				var(--foreground) 15%, transparent) 0deg)"
				aria-hidden="true"
			>
				<span class="bg-card absolute inset-[3px] rounded-full"></span>
			</span>
		{/if}
		{#if wide.current}
			<span class="max-w-44 truncate font-medium">{view.headline}</span>
			{#if view.percentText}
				<span class="text-muted-foreground tabular-nums">{view.percentText}</span>
			{/if}
			{#if view.leftShort}
				<span class="text-muted-foreground" aria-hidden="true">·</span>
				<span class="text-muted-foreground whitespace-nowrap tabular-nums">{view.leftShort}</span>
			{/if}
		{/if}
	{/snippet}

	{#snippet title()}{heading}{/snippet}

	{#if wide.current}
		<Popover.Root bind:open>
			<Popover.Trigger class={trigger} aria-label={label} {...rest}>
				{@render face()}
			</Popover.Trigger>
			<Popover.Content align="end" sideOffset={8} class="w-96 rounded-2xl p-4 shadow-xl">
				<DeferredComponent
					load={() => import('#lib/components/workflow/RunCard.svelte')}
					failureTitle="The run's details failed to load"
					props={{ view, title, action, notify: true }}
				/>
			</Popover.Content>
		</Popover.Root>
	{:else}
		<button
			type="button"
			class={trigger}
			aria-label={label}
			aria-haspopup="dialog"
			aria-expanded={open}
			onclick={() => (open = true)}
			{...rest}
		>
			{@render face()}
		</button>
		{#if open}
			<DeferredComponent
				load={() => import('#lib/components/workflow/RunSheet.svelte')}
				failureTitle="The run's details failed to load"
				props={{ view, heading, action, onClose: () => (open = false) }}
			>
				{#snippet pending()}{/snippet}
			</DeferredComponent>
		{/if}
	{/if}
{/if}
