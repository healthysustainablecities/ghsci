<script lang="ts">
	// Level 3 of the run status: the run log, a page of its own over the workspace.
	// Left: the run's phases, one line each, then the earlier runs. Right: the
	// chosen phase's steps, from the inspector in its embedded mode. The failed
	// phase is chosen first, else the running one, else the last. The log owns no
	// action: running, cancelling and re-running live in the chip's summary.
	import type { Snippet } from 'svelte';
	import { ArrowLeft, ChevronDown } from '@lucide/svelte';
	import type { HistoryRun } from '#lib/api/runHistory.svelte.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import { getLocale } from '#lib/paraglide/runtime.js';
	import { runLabel, statusCondition } from '#lib/workflow/vocabulary.js';
	import { formatElapsed, phaseState, runDuration, type WorkflowPhaseView } from './model';
	import WorkflowInspectorImplementation from './WorkflowInspectorImplementation.svelte';

	const KIND: Record<string, () => string> = {
		required: m.run_scope_update,
		phase_only: m.run_scope_phase,
		through_descendants: m.run_scope_onward
	};

	const stamp = (ms: number) =>
		new Date(ms).toLocaleString(getLocale(), {
			day: 'numeric',
			month: 'short',
			hour: '2-digit',
			minute: '2-digit'
		});
	/** A run's first start and, once every started phase has ended, how long it
	 *  took. A phase still running leaves the duration out: the result word says so. */
	function span(phases: ReadonlyArray<{ start?: string | null; end?: string | null }>) {
		const starts = phases.flatMap((p) => (p.start ? [Date.parse(p.start)] : []));
		const ends = phases.flatMap((p) => (p.end ? [Date.parse(p.end)] : []));
		const start = starts.length ? Math.min(...starts) : NaN;
		if (Number.isNaN(start)) return { start: null, when: '—', took: null };
		const open = phases.some((p) => p.start && !p.end);
		const took =
			open || !ends.length ? null : formatElapsed(new Date(start).toISOString(), Math.max(...ends));
		return { start, when: stamp(start), took };
	}
	// Only the phases the run executed: the server backfills the rest from the
	// run that produced the current output, with that run's times.
	const times = (run: HistoryRun) =>
		span(
			(run.phases ?? [])
				.filter((p) => p.in_run)
				.map((p) => ({ start: p.started_at, end: p.completed_at }))
		);

	let {
		phases,
		summary,
		onClose,
		failure,
		history = null,
		currentRunId = null,
		selectedRunId = null,
		onSelectRun
	}: {
		phases: ReadonlyArray<WorkflowPhaseView>;
		summary: string;
		onClose: () => void;
		/** The failure diagnostics, shown with the failed phase. */
		failure?: Snippet;
		/** The project's runs, newest first; null when the server has no history. */
		history?: HistoryRun[] | null;
		currentRunId?: string | null;
		/** An earlier run being looked at, or null for the latest. */
		selectedRunId?: string | null;
		onSelectRun?: (id: string | null) => void;
	} = $props();

	const earlier = $derived((history ?? []).filter((r) => r.workflow_run_id !== currentRunId));
	const first = $derived(
		phases.find((p) => p.status === 'failed') ??
			phases.find((p) => p.status === 'running' || p.status === 'ready') ??
			phases.at(-1)
	);
	let chosen = $state<string | null>(null);
	const phase = $derived(phases.find((p) => p.key === chosen) ?? first);
	// Phone: earlier runs fold away so the steps stay near the top.
	let showEarlier = $state(false);
	const started = $derived(
		span(
			phases
				.filter((p) => p.inRun !== false)
				.map((p) => ({ start: p.startedAt, end: p.completedAt }))
		).start
	);
	// The header describes the run on screen: an earlier one says its own result.
	const selected = $derived(
		selectedRunId ? (history ?? []).find((r) => r.workflow_run_id === selectedRunId) : undefined
	);
	const heading = $derived(
		selected
			? [runLabel(selected.status), KIND[selected.scope]?.()].filter(Boolean).join(' · ')
			: summary
	);

	let view: HTMLElement;
	$effect(() => {
		const opener = document.activeElement;
		view.focus();
		return () => {
			// Opened from the run summary, the opener left with its popover: the
			// chip that holds the summary takes focus instead.
			const back =
				opener instanceof HTMLElement && opener.isConnected
					? opener
					: document.querySelector<HTMLElement>('[data-run-chip]');
			back?.focus();
		};
	});
</script>

<!-- A view of its own over the workspace: focus moves in when it opens and goes
	 back to whatever opened it when it closes. Escape closes it from inside;
	 popovers and menus are portalled out of it and claim their own Escape. -->
<svelte:window
	onkeydown={(e) => {
		if (e.key === 'Escape' && !e.defaultPrevented && view.contains(e.target as Node)) onClose();
	}}
/>

<section
	bind:this={view}
	tabindex="-1"
	class="bg-background absolute inset-0 z-40 flex min-h-0 flex-col outline-hidden"
	aria-label={m.run_log_title()}
>
	<header class="flex shrink-0 items-center gap-3 border-b px-4 py-2.5">
		<Button variant="ghost" size="sm" onclick={onClose}>
			<ArrowLeft class="size-4" aria-hidden="true" />
			{m.run_log_back()}
		</Button>
		<div class="min-w-0">
			<h2 class="text-base font-semibold">{m.run_log_title()}</h2>
			<p class="text-muted-foreground truncate text-xs">
				{heading}{started ? ` · ${m.run_log_started({ time: stamp(started) })}` : ''}
			</p>
		</div>
	</header>

	<div class="flex min-h-0 flex-1 flex-col sm:flex-row">
		<nav
			class="shrink-0 overflow-y-auto border-b p-3 max-sm:max-h-[45%] sm:w-72 sm:border-r sm:border-b-0"
			aria-label={m.run_log_phases()}
		>
			<div class="flex items-center px-2 pb-1">
				<p
					class="text-muted-foreground flex-1 text-[0.6875rem] font-medium tracking-wide uppercase"
				>
					{selectedRunId ? m.run_log_earlier_run() : m.run_log_latest()}
				</p>
				{#if selectedRunId}
					<button
						type="button"
						class="text-muted-foreground hover:text-foreground text-xs underline underline-offset-2"
						onclick={() => onSelectRun?.(null)}
					>
						{m.run_log_back_latest()}
					</button>
				{/if}
			</div>
			<ul class="space-y-0.5">
				{#each phases as p (p.key)}
					{@const state = phaseState(p)}
					<li>
						<button
							type="button"
							aria-current={p.key === phase?.key}
							onclick={() => (chosen = p.key)}
							class={cn(
								'hover:bg-accent flex w-full items-center gap-2.5 rounded-md px-2 py-2 text-left text-sm',
								p.key === phase?.key && 'bg-accent'
							)}
						>
							<span class="size-2 shrink-0 rounded-full {conditionDotClass(state.condition)}"
							></span>
							<span class="min-w-0 flex-1">
								<span class="block truncate font-medium">{p.label}</span>
								<span class="block text-xs">
									<span class={conditionTextClass(state.condition)}>{state.label}</span>
									<span class="text-muted-foreground tabular-nums">
										· {[
											p.stepsTotal
												? m.run_step({ done: p.stepsDone ?? 0, total: p.stepsTotal })
												: null,
											runDuration(p, Date.now())
										]
											.filter(Boolean)
											.join(' · ')}
									</span>
								</span>
							</span>
						</button>
					</li>
				{/each}
			</ul>

			<p
				class="text-muted-foreground mt-4 px-2 pb-1 text-[0.6875rem] font-medium tracking-wide uppercase max-sm:hidden"
			>
				{m.run_log_earlier_count({ count: earlier.length })}
			</p>
			<button
				type="button"
				class="text-muted-foreground mt-4 flex w-full items-center px-2 pb-1 text-[0.6875rem] font-medium tracking-wide uppercase sm:hidden"
				aria-expanded={showEarlier}
				onclick={() => (showEarlier = !showEarlier)}
			>
				<span class="flex-1 text-left">{m.run_log_earlier_count({ count: earlier.length })}</span>
				<ChevronDown
					class="size-3.5 transition-transform {showEarlier ? 'rotate-180' : ''}"
					aria-hidden="true"
				/>
			</button>
			<div data-testid="earlier-runs" class={showEarlier ? '' : 'max-sm:hidden'}>
				{#if history === null}
					<p class="text-muted-foreground px-2 text-xs">{m.run_log_no_history()}</p>
				{:else if !earlier.length}
					<p class="text-muted-foreground px-2 text-xs">{m.run_log_none()}</p>
				{:else}
					<ul class="space-y-0.5">
						{#each earlier as r (r.workflow_run_id)}
							{@const t = times(r)}
							<li>
								<button
									type="button"
									aria-current={r.workflow_run_id === selectedRunId}
									onclick={() => onSelectRun?.(r.workflow_run_id)}
									class={cn(
										'hover:bg-accent flex w-full items-center gap-2.5 rounded-md px-2 py-1.5 text-left text-sm',
										r.workflow_run_id === selectedRunId && 'bg-accent'
									)}
								>
									<span
										class="size-2 shrink-0 rounded-full {conditionDotClass(
											statusCondition(r.status)
										)}"
									></span>
									<span class="min-w-0 flex-1">
										<span class="block truncate">{t.when}</span>
										<span class="text-muted-foreground block text-xs">
											{[runLabel(r.status), KIND[r.scope]?.(), t.took].filter(Boolean).join(' · ')}
										</span>
									</span>
								</button>
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		</nav>

		<div class="flex min-h-0 flex-1 flex-col">
			{#if phase}
				<WorkflowInspectorImplementation title={phase.label} phases={[phase]}>
					{#if phase.status === 'failed' && failure}
						{@render failure()}
					{/if}
				</WorkflowInspectorImplementation>
			{/if}
		</div>
	</div>
</section>
