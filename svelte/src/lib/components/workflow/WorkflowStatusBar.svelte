<script lang="ts">
	import { Button, buttonVariants } from '#lib/components/ui/button/index.js';
	import { SegmentedProgress } from '#lib/components/ui/segmented-progress/index.js';
	import { cn } from '#lib/utils.js';
	import { Bell, BellRing, Check, ChevronDown, PanelRight, Play, Square } from '@lucide/svelte';
	import { MediaQuery } from 'svelte/reactivity';
	import * as DropdownMenu from '#lib/components/ui/dropdown-menu/index.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import DeferredComponent from '#lib/components/DeferredComponent.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { TOUR_ANCHORS } from '#lib/onboarding/tourAnchors.js';
	import { clock } from '#lib/workflow/clock.svelte.js';
	import { runNotify } from '#lib/workflow/notify.svelte.js';
	import { runProgress } from '#lib/workflow/progress.js';
	import { formatElapsed, type WorkflowBarAction, type WorkflowPhaseView } from './model';
	import { barTrack, runView } from './runView';

	let {
		title = 'Workflow',
		projectName = '',
		phases,
		running,
		action = null,
		affected = '',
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
		/** What the next run would update and check, said beside "Needs an update". */
		affected?: string;
		detailsOpen?: boolean;
		onDetailsToggle: () => void;
		onAction?: () => void | Promise<void>;
		onCheckForUpdates?: () => void | Promise<void>;
		onPhaseAction?: (phaseKey: string) => void | Promise<void>;
	} = $props();

	const EXECUTING = new Set(['ready', 'running', 'cancelling']);
	const active = $derived(running ?? phases.some((phase) => EXECUTING.has(phase.status)));
	const phaseActions = $derived(phases.filter((phase) => phase.action));

	// One bar in every state, the same two rows at the same height: what is going
	// on, then one equal cell per phase. Starting, running and finishing a run
	// change words, colours and fills, never the layout, so the map below never
	// moves. While a run goes its figures are its step counts
	// (lib/workflow/progress.ts); the shared clock ticks only its elapsed time.
	const view = $derived.by(() => {
		if (!active) return null;
		const now = clock.now;
		return runView(
			runProgress(phases),
			phases.map((phase) => ({
				key: phase.key,
				startedAt: phase.startedAt,
				completedAt: phase.completedAt,
				stepsTotal: phase.stepsTotal,
				stepsDone: phase.stepsDone,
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

	// The moment it ends well: the track is green and the bar says how long it
	// took, then it settles back to rest. Failure and cancellation have their own
	// banner and toast. Only the run this bar watched: the phases' earliest start
	// names it, so another project's last run never ends here.
	let finished = $state<{ took: string } | null>(null);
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
		finished = { took: (end && formatElapsed(start, Date.parse(end))) || '' };
	});
	$effect(() => {
		if (!finished) return;
		const settle = setTimeout(() => (finished = null), 8000);
		return () => clearTimeout(settle);
	});

	// At rest the clock is not read: durations of finished phases do not tick.
	const track = $derived(barTrack(phases, view, view ? clock.now : Date.now()));
	const conditions = $derived(new Set(track.map((cell) => cell.condition)));
	const restCondition = $derived(
		conditions.has('error')
			? 'error'
			: conditions.has('attention')
				? 'attention'
				: conditions.has('ok')
					? 'ok'
					: 'none'
	);
	const restHeadline = $derived(
		{
			error: m.run_bar_stopped(),
			attention: m.run_bar_update(),
			ok: m.run_bar_ready(),
			none: m.run_bar_never()
		}[restCondition]
	);

	// The page's own breakpoint: the analysis rail moves to a bottom sheet at the
	// same width. Below it the run opens in a sheet and buttons keep their icons.
	const wide = new MediaQuery('min-width: 40rem', true);

	// Beside the headline, never a row of its own, so the bar keeps its height. Too
	// long for a phone's bar, where the buttons take the room.
	const showAffected = $derived(wide.current && restCondition === 'attention' && !!affected);

	let sheetOpen = $state(false);
	$effect(() => {
		if (!view) sheetOpen = false;
	});

	function runPhase(phase: WorkflowPhaseView) {
		if (phase.action?.disabled || !onPhaseAction) return;
		void onPhaseAction(phase.key);
	}
</script>

<!-- The one live region for the run, outside the bar's changing text so it
	 outlives it: it says the phase as it changes and the end as it comes. -->
<span class="sr-only" role="status" data-testid="run-announcer">
	{view?.headline ?? (finished ? m.run_complete() : '')}
</span>

{#snippet headline()}
	{#if view}
		<Spinner class="text-busy-foreground size-4 shrink-0" aria-hidden="true" />
		{#if wide.current}
			<span class="text-[0.9375rem] font-semibold whitespace-nowrap">{view.headline}</span>
			{#if view.step}
				<span class="text-muted-foreground min-w-0 truncate text-sm">{view.step}</span>
			{/if}
		{:else}
			<span class="flex min-w-0 flex-col">
				<span class="truncate text-sm leading-5 font-semibold">{view.headline}</span>
				<span class="text-muted-foreground truncate text-xs leading-4 tabular-nums">
					{[view.stepShort, view.elapsed].filter(Boolean).join(' · ')}
				</span>
			</span>
		{/if}
	{:else if finished}
		<span
			class="bg-ok text-background flex size-4 shrink-0 items-center justify-center rounded-full"
		>
			<Check class="size-3" strokeWidth={3} aria-hidden="true" />
		</span>
		<span class="text-[0.9375rem] font-semibold whitespace-nowrap">{m.run_complete()}</span>
		{#if finished.took}
			<span class="text-muted-foreground truncate text-sm tabular-nums">
				{m.run_took({ time: finished.took })}
			</span>
		{/if}
	{:else}
		<span class="size-2 shrink-0 rounded-full {conditionDotClass(restCondition)}"></span>
		<span class="truncate text-[0.9375rem] font-semibold" class:shrink-0={showAffected}>
			{restHeadline}
		</span>
		{#if showAffected}
			<span class="text-muted-foreground min-w-0 truncate text-sm" title={affected}>
				{affected}
			</span>
		{/if}
	{/if}
{/snippet}

<section
	class="border-border bg-card flex shrink-0 flex-col gap-2 border-b px-3 py-2 sm:px-4"
	aria-label={title}
	data-testid="workflow-status-bar"
	data-tour={TOUR_ANCHORS.workflow}
>
	<div class="flex h-9 items-center gap-2.5">
		{#if view && !wide.current}
			<button
				type="button"
				aria-haspopup="dialog"
				aria-expanded={sheetOpen}
				onclick={() => (sheetOpen = true)}
				class="focus-visible:ring-ring flex h-full min-w-0 flex-1 items-center gap-2.5 rounded-md text-left outline-hidden focus-visible:ring-2"
				aria-label={`${view.headline}. ${m.run_show()}`}
			>
				{@render headline()}
				<ChevronDown class="text-muted-foreground ml-auto size-4 shrink-0" aria-hidden="true" />
			</button>
		{:else}
			<div class="flex min-w-0 flex-1 items-center gap-2.5">
				{@render headline()}
				{#if view}
					<span class="text-muted-foreground ml-auto text-sm whitespace-nowrap tabular-nums">
						{view.elapsed ? m.run_elapsed({ time: view.elapsed }) : ''}
					</span>
				{/if}
			</div>
		{/if}

		{#if action?.kind === 'run' && phaseActions.length}
			<div class="flex shrink-0" data-slot="workflow-run-control" data-tour={TOUR_ANCHORS.run}>
				<Button
					class="rounded-r-none border-r-white/20 max-sm:size-9 max-sm:px-0"
					disabled={action.disabled}
					onclick={() => void onAction?.()}
				>
					<Play class="size-3" aria-hidden="true" />
					<span class="max-sm:sr-only">{action.label}</span>
				</Button>
				<DropdownMenu.Root>
					<DropdownMenu.Trigger
						disabled={action.disabled}
						class={cn(
							buttonVariants({ variant: 'default', size: 'icon' }),
							'rounded-l-none border-l-white/20 max-sm:size-9'
						)}
						aria-label="Choose workflow run"
					>
						<ChevronDown class="size-3.5" aria-hidden="true" />
					</DropdownMenu.Trigger>
					<DropdownMenu.Content
						align="end"
						sideOffset={6}
						class="bg-popover text-popover-foreground z-50 w-72 rounded-lg border p-1 shadow-md outline-hidden"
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
				class="shrink-0 max-sm:size-9 max-sm:px-0"
				disabled={action.disabled}
				onclick={() => void onAction?.()}
			>
				<Square class="size-3" aria-hidden="true" />
				<span class="max-sm:sr-only">{action.label}</span>
			</Button>
		{/if}

		{#if view && wide.current && runNotify.supported}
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
			class="shrink-0 max-sm:size-9 max-sm:px-0"
			aria-expanded={detailsOpen}
			aria-controls="workflow-inspector"
			onclick={onDetailsToggle}
		>
			<PanelRight class="size-4" aria-hidden="true" />
			<span class="max-sm:sr-only">{detailsOpen ? 'Hide details' : 'Details'}</span>
		</Button>
	</div>

	<div class="flex flex-col gap-1">
		<SegmentedProgress
			segments={track.map((cell) => cell.segment)}
			value={view ? view.percent : finished ? 100 : null}
			valueText={view?.valueText ?? (finished ? m.run_complete() : restHeadline)}
			label={m.run_progress_label()}
		/>
		<ol class="flex h-4 gap-1" aria-label="Workflow phases">
			{#each track as cell (cell.key)}
				<li
					class="flex min-w-0 flex-1 basis-0 items-center gap-1 text-xs leading-4 whitespace-nowrap"
				>
					<span
						class={cn(
							'truncate font-medium',
							cell.condition === 'none' ? 'text-muted-foreground' : 'text-foreground'
						)}
					>
						<span class="sm:hidden">{cell.short}</span>
						<span class="max-sm:hidden">{cell.name}</span>
					</span>
					{#if cell.status}
						<span class="hidden truncate sm:inline {conditionTextClass(cell.condition)}">
							{cell.status}
						</span>
					{/if}
					{#if cell.meta}
						<span
							class={cn(
								'shrink-0 tabular-nums',
								cell.condition === 'busy' ? 'text-busy-foreground' : 'text-muted-foreground'
							)}
						>
							· {cell.meta}
						</span>
					{/if}
				</li>
			{/each}
		</ol>
	</div>
</section>

{#if view && sheetOpen}
	<DeferredComponent
		load={() => import('./RunSheet.svelte')}
		failureTitle="The run's details failed to load"
		props={{
			view,
			heading: [projectName, m.run_card_title()].filter(Boolean).join(' · '),
			cancelLabel: action?.kind === 'cancel' ? action.label : undefined,
			cancelDisabled: !!action?.disabled,
			onCancel: action?.kind === 'cancel' ? () => void onAction?.() : undefined,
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
