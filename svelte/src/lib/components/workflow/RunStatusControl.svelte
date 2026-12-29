<script lang="ts">
	// How the run stands, on every project page: an icon and a few words, with the Details
	// button that opens the run panel, and the one action the state asks for. Short of room,
	// the project's name gives way first; then the words end in an ellipsis. Below 1280 px
	// Cancel is in the panel, below 1024 px the count goes, and on a phone only the icon and
	// the count stay, or the words of a run that has no count. The end-of-run message is RunSignals'.
	import { Play, Square } from '@lucide/svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import { currentRun, RUN_DETAILS } from '#lib/workflow/currentRun.svelte.js';
	import type { ProjectRun } from '#lib/workflow/projectRun.svelte.js';
	import { untrack } from 'svelte';
	import ConditionIcon from './ConditionIcon.svelte';

	let { run: given }: { run: ProjectRun } = $props();
	// One run for as long as this stands (the caller keys it): in the flush that takes a
	// project's run away, what is already queued here must not read an empty one.
	const run = untrack(() => given);

	const status = $derived(run.status);
	const ask = $derived(status.ask);

	// The live region says the phase as it changes, then how a run watched here ended,
	// held for a while (not cleared by the clock's ticks). A cancelled one was a choice.
	let wasRunning = false;
	let finished = $state(false);
	$effect(() => {
		const running = run.running;
		if (wasRunning && !running && untrack(() => status.condition) !== 'none') finished = true;
		if (running) finished = false;
		wasRunning = running;
	});
	$effect(() => {
		if (!finished) return;
		const settle = setTimeout(() => (finished = false), 8000);
		return () => clearTimeout(settle);
	});
</script>

<!-- The one live region for the run. -->
<span class="sr-only" role="status">
	{status.announce ||
		(finished ? (status.condition === 'ok' ? m.run_complete() : status.answer) : '')}
</span>

<div class="relative flex h-8 min-w-0 items-center rounded-full border text-sm">
	{#if status.percent !== null}
		<!-- The run's progress as the control's own bottom edge. -->
		<span class="pointer-events-none absolute inset-0 overflow-hidden rounded-full">
			<span
				class="bg-busy-foreground/70 absolute bottom-0 left-0 h-0.5 transition-[width] duration-500"
				style:width="{status.percent}%"
			></span>
		</span>
	{/if}
	<button
		type="button"
		id={RUN_DETAILS}
		aria-expanded={currentRun.panelOpen}
		onclick={() => (currentRun.panelOpen ? currentRun.close() : currentRun.open())}
		class="hover:bg-accent aria-expanded:bg-accent focus-visible:ring-ring touch-area flex h-full min-w-0 items-center gap-2 rounded-full px-3 whitespace-nowrap outline-hidden focus-visible:ring-2"
	>
		<ConditionIcon condition={status.condition} icon={status.icon} />
		<!-- On a phone the count stands for the words; a run without one still says them. -->
		<span
			class={['truncate font-medium', (status.detail || !run.running) && 'max-sm:sr-only']}
			title={status.headline}
		>
			{status.headline}
		</span>
		{#if status.detail}
			<span class="text-muted-foreground tabular-nums sm:max-lg:hidden">{status.detail}</span>
		{/if}
		<span class="bg-border h-4 w-px shrink-0 max-sm:hidden" aria-hidden="true"></span>
		<span class="font-medium max-sm:sr-only">{m.run_details()}</span>
	</button>
	{#if ask?.kind === 'link'}
		<a
			href={ask.href}
			class="bg-primary text-primary-foreground hover:bg-primary/90 touch-area mr-0.5 flex h-7 shrink-0 items-center rounded-full px-3 text-xs font-medium max-sm:hidden"
		>
			{ask.label}
		</a>
	{:else if ask}
		<button
			type="button"
			disabled={ask.disabled}
			onclick={() => void run.act(ask.kind)}
			class={cn(
				'touch-area mr-0.5 flex h-7 shrink-0 items-center gap-1.5 rounded-full px-3 text-xs font-medium disabled:opacity-50',
				ask.kind === 'cancel'
					? 'text-muted-foreground hover:bg-accent hover:text-foreground max-xl:hidden'
					: 'bg-primary text-primary-foreground hover:bg-primary/90 max-sm:hidden'
			)}
		>
			{#if ask.kind === 'cancel'}
				<Square class="size-2.5" aria-hidden="true" />
			{:else}
				<Play class="size-2.5" aria-hidden="true" />
			{/if}
			{ask.label}
		</button>
	{/if}
</div>
