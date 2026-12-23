<script lang="ts">
	// Level 0 of the run status: a dot and a few words, with the one action the
	// state asks for joined to it. Click it for level 1 (RunSummary): a popover
	// on a wide screen, a bottom sheet on a phone. The state is read once, by
	// runStatus; this only draws it. The end-of-run toast is RunSignals'.
	import { ChevronDown, Clock, Play, Square } from '@lucide/svelte';
	import * as Popover from '#lib/components/ui/popover/index.js';
	import * as Sheet from '#lib/components/ui/sheet/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import { runStatus, type RunStatusSource } from '#lib/workflow/runStatus.js';
	import { untrack } from 'svelte';
	import RunSummary from './RunSummary.svelte';

	let {
		source,
		variant = 'popover',
		dotOnly = false,
		class: className
	}: {
		source: RunStatusSource;
		variant?: 'popover' | 'sheet';
		/** Just the dot, for the phone's map pill. */
		dotOnly?: boolean;
		class?: string;
	} = $props();

	const status = $derived(runStatus(source));
	const ask = $derived(status.ask);

	let open = $state(false);
	const openLog = () => {
		open = false;
		source.onOpenLog();
	};

	// The live region says the phase as it changes, then "complete" when a run
	// watched here succeeds, held for a while (not cleared by the clock's ticks).
	let wasRunning = false;
	let finished = $state(false);
	$effect(() => {
		const running = source.running;
		if (wasRunning && !running && untrack(() => status.condition) === 'ok') finished = true;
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
<span class="sr-only" role="status">{status.announce || (finished ? m.run_complete() : '')}</span>

{#snippet dot()}
	{#if status.icon === 'spinner'}
		<Spinner class="size-3.5 shrink-0 {conditionTextClass(status.condition)}" aria-hidden="true" />
	{:else if status.icon === 'clock'}
		<Clock class="size-3.5 shrink-0 {conditionTextClass(status.condition)}" aria-hidden="true" />
	{:else}
		<span class="size-2 shrink-0 rounded-full {conditionDotClass(status.condition)}"></span>
	{/if}
{/snippet}

{#snippet face()}
	{@render dot()}
	{#if !dotOnly}
		<span class="truncate font-medium">{status.headline}</span>
		{#if status.detail}
			<span class="text-muted-foreground truncate tabular-nums">· {status.detail}</span>
		{/if}
		<ChevronDown class="text-muted-foreground size-3.5 shrink-0" aria-hidden="true" />
	{/if}
{/snippet}

{#if variant === 'popover'}
	<div
		class={cn(
			'relative flex h-8 min-w-0 items-center overflow-hidden rounded-full border text-sm',
			className
		)}
	>
		{#if status.percent !== null}
			<!-- The run's progress as the chip's own bottom edge. -->
			<span
				class="bg-busy-foreground/70 pointer-events-none absolute bottom-0 left-0 h-0.5 transition-[width] duration-500"
				style:width="{status.percent}%"
			></span>
		{/if}
		<Popover.Root bind:open>
			<Popover.Trigger
				aria-label={m.run_show_status({ headline: status.headline })}
				data-run-chip
				class="hover:bg-accent focus-visible:ring-ring flex h-full min-w-0 items-center gap-2 rounded-full px-3 outline-hidden focus-visible:ring-2"
			>
				{@render face()}
			</Popover.Trigger>
			<Popover.Content align="start" sideOffset={6} class="p-3" aria-label={m.run_status_title()}>
				<RunSummary {source} {status} onOpenLog={openLog} />
			</Popover.Content>
		</Popover.Root>
		{#if ask?.kind === 'link'}
			<a
				href={ask.href}
				class="bg-primary text-primary-foreground hover:bg-primary/90 mr-0.5 flex h-7 shrink-0 items-center rounded-full px-3 text-xs font-medium"
			>
				{ask.label}
			</a>
		{:else if ask}
			<button
				type="button"
				disabled={ask.disabled}
				onclick={() => void source.onAction?.(ask.kind)}
				class={cn(
					'flex shrink-0 items-center gap-1.5 text-xs font-medium disabled:opacity-50',
					ask.kind === 'cancel'
						? 'text-muted-foreground hover:text-foreground h-full border-l px-3'
						: 'bg-primary text-primary-foreground hover:bg-primary/90 mr-0.5 h-7 rounded-full px-3'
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
{:else}
	<button
		type="button"
		aria-label={m.run_show_status({ headline: status.headline })}
		data-run-chip
		onclick={() => (open = true)}
		class={cn('flex min-w-0 items-center gap-2', className)}
	>
		{@render face()}
	</button>
	<Sheet.Root bind:open>
		<Sheet.Content>
			<Sheet.Title class="sr-only">{m.run_status_title()}</Sheet.Title>
			<div class="[&>div]:w-full">
				<RunSummary {source} {status} primary={ask} onOpenLog={openLog} />
			</div>
		</Sheet.Content>
	</Sheet.Root>
{/if}
