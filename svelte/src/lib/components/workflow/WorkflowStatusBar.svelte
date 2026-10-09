<script lang="ts">
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { cn } from '#lib/utils.js';
	import { ChevronDown, ChevronRight, Play, Square } from '@lucide/svelte';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';
	import {
		phaseState,
		runDuration,
		runTimes,
		showsDuration,
		type WorkflowBarAction,
		type WorkflowPhaseView
	} from './model';

	let {
		title = 'Workflow',
		phases,
		action = null,
		detailsOpen = false,
		onDetailsToggle,
		onAction,
		onCheckForUpdates,
		onPhaseAction
	}: {
		title?: string;
		phases: ReadonlyArray<WorkflowPhaseView>;
		action?: WorkflowBarAction | null;
		detailsOpen?: boolean;
		onDetailsToggle: () => void;
		onAction?: () => void | Promise<void>;
		onCheckForUpdates?: () => void | Promise<void>;
		onPhaseAction?: (phaseKey: string) => void | Promise<void>;
	} = $props();

	const activePhase = $derived(
		phases.find((phase) => ['ready', 'running', 'cancelling'].includes(phase.status)) ?? null
	);
	const activeProgress = $derived(
		activePhase?.tasksTotal
			? ((activePhase.tasksSucceeded ?? 0) / activePhase.tasksTotal) * 100
			: null
	);
	const phaseActions = $derived(phases.filter((phase) => phase.action));

	// The clock ticks locally rather than arriving with the 1.5s poll: the phase's
	// start instant is fixed, so elapsed time is derivable, and a duration that
	// advanced in 1.5s jumps would read as a stuttering timer.
	let now = $state(Date.now());
	$effect(() => {
		if (!activePhase?.startedAt) return;
		const tick = setInterval(() => (now = Date.now()), 1000);
		return () => clearInterval(tick);
	});

	function runPhase(phase: WorkflowPhaseView) {
		if (phase.action?.disabled || !onPhaseAction) return;
		void onPhaseAction(phase.key);
	}
</script>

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
				{@const duration = runDuration(phase, now)}
				<li class="flex items-center gap-1.5">
					{#if index > 0}
						<!-- A stepper rail, not a breadcrumb chevron: `>` says "then", a
							 connector that fills once the phase behind it has finished says
							 how far the run has actually got. Neutral on purpose — the dots
							 carry condition, and a coloured rail would read as a verdict on
							 the phase behind it, which "finished" is not: a failed phase has
							 a `completedAt` too. -->
						{@const traversed = Boolean(phases[index - 1].completedAt)}
						<span
							class={`h-px w-8 shrink-0 ${traversed ? 'bg-muted-foreground/50' : 'bg-border'}`}
							aria-hidden="true"
						></span>
					{/if}
					{#if phase === activePhase}
						<!-- The app's one running indicator, same as the top bar's run pill —
							 a pulsing dot reads as a status colour, not as work in flight. -->
						<Spinner class={`size-3.5 ${conditionTextClass(state.condition)}`} aria-hidden="true" />
					{:else}
						<span class={`size-2 shrink-0 rounded-full ${conditionDotClass(state.condition)}`}
						></span>
					{/if}
					<span class="text-foreground text-sm font-medium whitespace-nowrap">{phase.label}</span>
					{#if phase === activePhase}
						<!-- The one live region for run progress. It announces the PHASE and its
							 task tally, not the percentage: the hairline below carries the same
							 `activeProgress` and updates every 1.5s, which read aloud would be
							 unusable. The inline duplicate of that bar used to sit here. -->
						<div
							class="ml-1 flex items-center gap-1.5"
							role="status"
							aria-live="polite"
							aria-label={`${phase.label} progress`}
						>
							<span class="text-muted-foreground min-w-8 text-xs tabular-nums">
								{#if phase.tasksTotal}
									{phase.tasksSucceeded ?? 0} of {phase.tasksTotal}
								{:else}
									Active
								{/if}
							</span>
						</div>
						{#if duration}
							<!-- Outside the live region on purpose: a value that changes every
								 second inside `aria-live` is announced every second. The region
								 above already carries the phase and its tally. -->
							<span class="text-muted-foreground text-xs tabular-nums" aria-hidden="true">
								{duration}
							</span>
						{/if}
					{:else}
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
					{/if}
				</li>
			{/each}
		</ol>
	</div>

	{#if action?.kind === 'run' && phaseActions.length}
		<div class="flex shrink-0" data-slot="workflow-run-control" data-tour={TOUR_ANCHORS.run}>
			<Button
				size="xs"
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
						buttonVariants({ variant: 'default', size: 'icon-xs' }),
						'rounded-l-none border-l-white/20 px-1'
					)}
					aria-label="Choose workflow run"
				>
					<ChevronDown class="size-3" aria-hidden="true" />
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
			size="xs"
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
		class={cn(buttonVariants({ variant: 'ghost', size: 'sm' }), 'h-8 shrink-0 gap-1 px-2 text-sm')}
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

	{#if activePhase}
		<Progress
			class="absolute inset-x-0 bottom-0 h-0.5 rounded-none"
			value={activeProgress}
			aria-label={`${activePhase.label} overall phase progress`}
		/>
	{/if}
</section>
