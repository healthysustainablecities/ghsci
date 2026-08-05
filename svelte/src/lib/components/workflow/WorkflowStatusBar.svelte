<script lang="ts">
	import { Button, buttonVariants } from '$lib/components/ui/button';
	import { Progress } from '$lib/components/ui/progress';
	import { cn } from '$lib/utils';
	import { ChevronDown, ChevronRight, Play, Square } from '@lucide/svelte';
	import { DropdownMenu } from 'bits-ui';
	import { conditionDotClass, conditionTextClass } from '$lib/components/ui/status-pill';
	import { TOUR_ANCHORS } from '$lib/onboarding/tourAnchors';
	import { phaseState, type WorkflowBarAction, type WorkflowPhaseView } from './model';

	let {
		title = 'Workflow',
		phases,
		action = null,
		detailsOpen = false,
		onDetailsToggle,
		onAction,
		onPhaseAction
	}: {
		title?: string;
		phases: ReadonlyArray<WorkflowPhaseView>;
		action?: WorkflowBarAction | null;
		detailsOpen?: boolean;
		onDetailsToggle: () => void;
		onAction?: () => void | Promise<void>;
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
				<li class="flex items-center gap-1.5">
					{#if index > 0}
						<ChevronRight class="text-muted-foreground/40 size-3.5" aria-hidden="true" />
					{/if}
					<span
						class={`size-2 shrink-0 rounded-full ${conditionDotClass(state.condition)} ${phase === activePhase ? 'animate-pulse ring-2 ring-blue-500/20' : ''}`}
					></span>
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
									{phase.tasksSucceeded ?? 0}/{phase.tasksTotal}
								{:else}
									Active
								{/if}
							</span>
						</div>
					{:else}
						<span class={`hidden text-xs sm:inline ${conditionTextClass(state.condition)}`}>
							{state.label}
						</span>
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
				<DropdownMenu.Portal>
					<DropdownMenu.Content
						align="end"
						sideOffset={6}
						class="bg-popover text-popover-foreground z-50 min-w-64 rounded-lg border p-1 shadow-md outline-none"
					>
						<DropdownMenu.Item
							onSelect={() => void onAction?.()}
							class="data-highlighted:bg-accent data-highlighted:text-accent-foreground flex cursor-pointer flex-col items-start rounded-md px-2 py-1.5 text-sm outline-none"
						>
							<span class="font-medium">Run complete workflow</span>
						</DropdownMenu.Item>
						<DropdownMenu.Separator class="bg-border my-1 h-px" />

						{#each phaseActions as phase (phase.key)}
							<DropdownMenu.Item
								disabled={phase.action?.disabled}
								onSelect={() => runPhase(phase)}
								title={phase.action?.title}
								class="data-highlighted:bg-accent data-highlighted:text-accent-foreground data-disabled:pointer-events-none data-disabled:opacity-50 flex cursor-pointer flex-col items-start rounded-md px-2 py-1.5 text-sm outline-none"
							>
								<span class="font-medium">{phase.action?.label}</span>
							</DropdownMenu.Item>
						{/each}
					</DropdownMenu.Content>
				</DropdownMenu.Portal>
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
