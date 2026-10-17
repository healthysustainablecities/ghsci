<script lang="ts">
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import { SegmentedProgress } from '#lib/components/ui/segmented-progress/index.js';
	import { cn } from '#lib/utils.js';
	import { Check, ChevronDown, ChevronRight, Play, Square } from '@lucide/svelte';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';
	import { clock } from '#lib/workflow/clock.svelte.js';
	import { runProgress } from '#lib/workflow/progress.js';
	import {
		formatElapsed,
		phaseState,
		runDuration,
		runTimes,
		showsDuration,
		type WorkflowBarAction,
		type WorkflowPhaseView
	} from './model';
	import RunStrip from './RunStrip.svelte';
	import { runView } from './runView';

	let {
		title = 'Workflow',
		projectName = '',
		phases,
		running,
		action = null,
		detailsOpen = false,
		onDetailsToggle,
		onAction,
		onCheckForUpdates,
		onPhaseAction
	}: {
		title?: string;
		/** Names the run in the phone's run sheet. */
		projectName?: string;
		phases: ReadonlyArray<WorkflowPhaseView>;
		/** Whether a run is going. Omitted, a phase executing says so. */
		running?: boolean;
		action?: WorkflowBarAction | null;
		detailsOpen?: boolean;
		onDetailsToggle: () => void;
		onAction?: () => void | Promise<void>;
		onCheckForUpdates?: () => void | Promise<void>;
		onPhaseAction?: (phaseKey: string) => void | Promise<void>;
	} = $props();

	const EXECUTING = new Set(['ready', 'running', 'cancelling']);
	const active = $derived(running ?? phases.some((phase) => EXECUTING.has(phase.status)));
	const phaseActions = $derived(phases.filter((phase) => phase.action));

	// While a run is going the bar becomes the run strip: one time-weighted track
	// for the whole run (lib/workflow/progress.ts), read against the shared clock.
	const view = $derived.by(() => {
		if (!active) return null;
		const now = clock.now;
		return runView(
			runProgress(phases, now),
			phases.map((phase) => ({
				key: phase.key,
				startedAt: phase.startedAt,
				completedAt: phase.completedAt,
				tasksTotal: phase.tasksTotal,
				tasksSucceeded: phase.tasksSucceeded,
				stepLabel: phase.tasks?.find((task) => task.status === 'running')?.label
			})),
			now,
			{
				cancelling:
					phases.some((phase) => phase.status === 'cancelling') ||
					(action?.kind === 'cancel' && !!action.disabled)
			}
		);
	});

	// The moment it ends well: the track turns green and says how long it took,
	// then the bar settles back to rest. Failure and cancellation have their own
	// banner and toast. Only the run this bar watched: the phases' earliest start
	// names it, so another project's last run never ends here.
	let finished = $state<{ took: string; weights: number[] } | null>(null);
	let watchedStart: string | null = null;
	const firstStart = (list: ReadonlyArray<WorkflowPhaseView>) =>
		list
			.filter((phase) => phase.inRun !== false)
			.map((phase) => phase.startedAt ?? '')
			.filter(Boolean)
			.sort()[0] ?? null;
	$effect(() => {
		if (active) {
			watchedStart = firstStart(phases);
			return;
		}
		const start = watchedStart;
		watchedStart = null;
		if (!start || firstStart(phases) !== start) return;
		const own = phases.filter((phase) => phase.inRun !== false);
		if (!own.every((phase) => phase.status === 'succeeded')) return;
		const end = own
			.map((phase) => phase.completedAt ?? '')
			.filter(Boolean)
			.sort()
			.at(-1);
		finished = {
			took: (end && formatElapsed(start, Date.parse(end))) || '',
			// The same widths the strip drew: runProgress decides when they are times.
			weights: runProgress(phases, Date.now()).segments.map((segment) => segment.weight)
		};
	});
	$effect(() => {
		if (!finished) return;
		const settle = setTimeout(() => (finished = null), 8000);
		return () => clearTimeout(settle);
	});

	function runPhase(phase: WorkflowPhaseView) {
		if (phase.action?.disabled || !onPhaseAction) return;
		void onPhaseAction(phase.key);
	}
</script>

<!-- The one live region for the run, outside the swapped branches below so it
	 outlives them: it says the phase as it changes and the end as it comes. -->
<span class="sr-only" role="status" data-testid="run-announcer">
	{view?.headline ?? (finished ? m.run_complete() : '')}
</span>
{#if view}
	<RunStrip
		{view}
		{projectName}
		cancelLabel={action?.kind === 'cancel' ? action.label : undefined}
		cancelDisabled={!!action?.disabled}
		onCancel={action?.kind === 'cancel' ? () => void onAction?.() : undefined}
		{detailsOpen}
		{onDetailsToggle}
	/>
{:else if finished}
	<section
		class="border-border bg-card flex shrink-0 flex-col gap-2 border-b px-3 pt-1.5 pb-2.5 sm:px-4 sm:pt-2.5"
		aria-label={title}
		data-testid="workflow-status-bar"
	>
		<div class="flex min-h-11 items-center gap-2.5 sm:min-h-8">
			<span
				class="bg-ok text-background flex size-[18px] shrink-0 items-center justify-center rounded-full"
			>
				<Check class="size-3" strokeWidth={3} aria-hidden="true" />
			</span>
			<span class="text-[15px] font-semibold">{m.run_complete()}</span>
			{#if finished.took}
				<span class="text-muted-foreground ml-auto text-sm tabular-nums">
					{m.run_took({ time: finished.took })}
				</span>
			{/if}
		</div>
		<SegmentedProgress
			segments={finished.weights.map((weight) => ({ weight, fill: 1, tone: 'ok' as const }))}
			value={100}
			label={m.run_progress_label()}
		/>
	</section>
{:else}
	<section
		class="border-border bg-card/95 relative flex min-h-11 shrink-0 items-center gap-2 border-b px-3 py-1.5"
		aria-label={title}
		data-testid="workflow-status-bar"
		data-tour={TOUR_ANCHORS.workflow}
	>
		<div class="flex min-w-0 flex-1 items-center gap-2.5 overflow-x-auto">
			<ol class="flex min-w-max items-center gap-1.5" aria-label="Workflow phases">
				{#each phases as phase, index (phase.key)}
					{@const state = phaseState(phase)}
					{@const duration = runDuration(phase, Date.now())}
					<li class="flex items-center gap-1.5">
						{#if index > 0}
							<!-- A stepper rail, not a breadcrumb chevron: a connector that fills
								 once the phase behind it has finished says how far the last run got.
								 Neutral on purpose — the dots carry condition, and a coloured rail
								 would read as a verdict on the phase behind it, which "finished" is
								 not: a failed phase has a `completedAt` too. -->
							{@const traversed = Boolean(phases[index - 1].completedAt)}
							<span
								class={`h-px w-8 shrink-0 ${traversed ? 'bg-muted-foreground/50' : 'bg-border'}`}
								aria-hidden="true"
							></span>
						{/if}
						<span class={`size-2 shrink-0 rounded-full ${conditionDotClass(state.condition)}`}
						></span>
						<span class="text-foreground text-sm font-medium whitespace-nowrap">{phase.label}</span>
						<span class={`hidden text-xs sm:inline ${conditionTextClass(state.condition)}`}>
							{state.label}
						</span>
						{#if duration && showsDuration(phase)}
							<!-- Total run time of a finished phase. Same `runDuration` the
								 inspector rows use, so the two never disagree. Muted and
								 responsive-hidden alongside the status word it trails.
								 Hidden when the row is reporting that there is no output: a
								 clock beside "Unavailable" times a build that is gone. -->
							<span
								class="text-muted-foreground/70 hidden text-xs tabular-nums sm:inline"
								title={runTimes(phase)}
							>
								{duration}
							</span>
						{/if}
					</li>
				{/each}
			</ol>
		</div>

		{#if action?.kind === 'run' && phaseActions.length}
			<div class="flex shrink-0" data-slot="workflow-run-control" data-tour={TOUR_ANCHORS.run}>
				<Button
					class="rounded-r-none border-r-white/20"
					disabled={action.disabled}
					onclick={() => void onAction?.()}
				>
					<Play class="size-3" aria-hidden="true" />
					{action.label}
				</Button>
				<DropdownMenu.Root>
					<DropdownMenu.Trigger
						disabled={action.disabled}
						class={cn(
							buttonVariants({ variant: 'default', size: 'icon' }),
							'rounded-l-none border-l-white/20'
						)}
						aria-label="Choose workflow run"
					>
						<ChevronDown class="size-3.5" aria-hidden="true" />
					</DropdownMenu.Trigger>
					<DropdownMenu.Content
						align="end"
						sideOffset={6}
						class="bg-popover text-popover-foreground z-50 w-72 rounded-lg border p-1 shadow-md outline-none"
					>
						<DropdownMenu.Item
							onSelect={() => void onAction?.()}
							class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer flex-col items-start rounded-md px-2 py-1.5 text-sm"
						>
							<span class="font-medium">Run complete workflow</span>
						</DropdownMenu.Item>
						<DropdownMenu.Separator />
						{#if onCheckForUpdates}
							<DropdownMenu.Item
								onSelect={() => void onCheckForUpdates?.()}
								class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer flex-col items-start rounded-md px-2 py-1.5 text-sm"
							>
								<span class="font-medium">Check for source updates</span>
								<span class="text-muted-foreground text-xs">
									Look for newer source data, then run every step
								</span>
							</DropdownMenu.Item>
							<DropdownMenu.Separator />
						{/if}

						<!-- The only place a single phase runs, so what it does is printed, not
							 hidden in a tooltip: running one phase invalidates the ones after it. -->
						{#each phaseActions as phase (phase.key)}
							<DropdownMenu.Item
								disabled={phase.action?.disabled}
								onSelect={() => runPhase(phase)}
								class="data-highlighted:bg-accent data-highlighted:text-accent-foreground data-disabled:pointer-events-none data-disabled:opacity-50 flex cursor-pointer flex-col items-start rounded-md px-2 py-1.5 text-sm"
							>
								<span class="font-medium">{phase.action?.label}</span>
								{#if phase.action?.hint}
									<span class="text-muted-foreground text-xs">{phase.action.hint}</span>
								{/if}
							</DropdownMenu.Item>
						{/each}
					</DropdownMenu.Content>
				</DropdownMenu.Root>
			</div>
		{:else if action}
			<Button
				variant="outline"
				class="shrink-0"
				disabled={action.disabled}
				onclick={() => void onAction?.()}
			>
				<Square class="size-3" aria-hidden="true" />
				{action.label}
			</Button>
		{/if}

		<button
			type="button"
			class={cn(
				buttonVariants({ variant: 'ghost', size: 'sm' }),
				'h-8 shrink-0 gap-1 px-2 text-sm'
			)}
			aria-expanded={detailsOpen}
			aria-controls="workflow-inspector"
			onclick={onDetailsToggle}
		>
			{detailsOpen ? 'Hide details' : 'Details'}
			<ChevronRight
				class={`size-3 transition-transform ${detailsOpen ? 'rotate-180' : ''}`}
				aria-hidden="true"
			/>
		</button>
	</section>
{/if}
