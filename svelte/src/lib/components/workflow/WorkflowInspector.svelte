<script lang="ts">
	import type { Snippet } from 'svelte';
	import { TriangleAlert, X } from '@lucide/svelte';
	import { Button, buttonVariants } from '$lib/components/ui/button';
	import { Progress } from '$lib/components/ui/progress';
	import { cn } from '$lib/utils';
	import { conditionDotClass, conditionTextClass } from '$lib/components/ui/status-pill';
	import { phaseState, type WorkflowPhaseView } from './model';
	import { runLabel, statusCondition } from '$lib/workflow/vocabulary';

	let {
		open,
		title = 'Workflow',
		summary,
		phases,
		busy = false,
		onClose,
		onPhaseAction,
		children
	}: {
		open: boolean;
		title?: string;
		summary: string;
		phases: ReadonlyArray<WorkflowPhaseView>;
		busy?: boolean;
		onClose: () => void;
		onPhaseAction?: (phaseKey: string) => void | Promise<void>;
		/** Rendered above the phase list. The caller owns whatever needs project
		 *  context — failure diagnostics, say — so this component stays
		 *  presentational and never learns about projects or run ids. */
		children?: Snippet;
	} = $props();

	function phaseProgress(phase: WorkflowPhaseView): number | null {
		return phase.tasksTotal ? ((phase.tasksSucceeded ?? 0) / phase.tasksTotal) * 100 : null;
	}

	function runPhaseAction(phase: WorkflowPhaseView) {
		if (!phase.action || phase.action.disabled || busy || !onPhaseAction) return;
		void onPhaseAction(phase.key);
	}

	function handleKeydown(event: KeyboardEvent) {
		if (open && event.key === 'Escape') onClose();
	}
</script>

<svelte:window onkeydown={handleKeydown} />

{#if open}
	<aside
		id="workflow-inspector"
		class="bg-card text-card-foreground absolute inset-0 z-30 flex min-h-0 flex-col border-l sm:static sm:w-96 sm:shrink-0"
		aria-label={`${title} details`}
		data-testid="workflow-inspector"
	>
		<header class="flex shrink-0 items-start justify-between gap-4 border-b px-4 py-3">
			<div class="min-w-0">
				<h2 class="text-base font-semibold">{title}</h2>
				<!-- Wraps rather than truncates: at this size the sentence no longer fits on
					 one line, and `truncate` cut it mid-word ("…while wor…"). -->
				<p class="text-muted-foreground mt-0.5 text-sm">
					{summary}. Updates automatically while work is running.
				</p>
			</div>
			<button
				type="button"
				class={cn(buttonVariants({ variant: 'ghost', size: 'icon-sm' }))}
				aria-label="Close workflow details"
				onclick={onClose}
			>
				<X class="size-4" />
			</button>
		</header>

		<div class="min-h-0 flex-1 overflow-y-auto p-3">
			{#if children}
				<div class="mb-3">{@render children()}</div>
			{/if}
			<ol class="space-y-2">
				{#each phases as phase, index (phase.key)}
					{@const state = phaseState(phase)}
					<li class="relative rounded-lg border px-3 py-2.5">
						<div class="flex items-start justify-between gap-3">
							<div class="flex min-w-0 items-start gap-2.5">
								<div class="flex flex-col items-center pt-1">
									<span class={`size-2.5 rounded-full ${conditionDotClass(state.condition)}`}
									></span>
									{#if index < phases.length - 1}
										<span class="bg-border mt-1 h-5 w-px"></span>
									{/if}
								</div>
								<div class="min-w-0">
									<p class="text-sm font-medium">{phase.label}</p>
									<!-- One line, one axis. It used to print the run status AND
										 "· Output {raw enum}" beside it — two vocabularies, one of
										 them not even translated. `phaseState` picks the axis that
										 matters for this row. -->
									<p class={`text-xs ${conditionTextClass(state.condition)}`}>
										{state.label}
									</p>
								</div>
							</div>
							{#if phase.action}
								<Button
									variant="outline"
									size="sm"
									class="h-8 shrink-0 text-sm"
									disabled={busy || phase.action.disabled}
									title={phase.action.title}
									onclick={() => runPhaseAction(phase)}>{phase.action.label}</Button
								>
							{/if}
						</div>

						{#if phase.status === 'running' || phase.status === 'ready'}
							<div class="mt-2 pl-5">
								<div class="mb-1 flex justify-between text-xs">
									<span class="text-muted-foreground">Phase progress</span>
									<span class="text-muted-foreground tabular-nums">
										{phase.tasksSucceeded ?? 0} of {phase.tasksTotal ?? 0} tasks
									</span>
								</div>
								<Progress value={phaseProgress(phase)} />
							</div>
						{:else if phase.tasksTotal}
							<p class="text-muted-foreground mt-1 pl-5 text-xs tabular-nums">
								{phase.tasksSucceeded ?? 0} of {phase.tasksTotal} tasks completed
							</p>
						{/if}

						{#if phase.tasks?.length}
							<ul class="mt-2 space-y-1 border-t pt-2 pl-5" aria-label={`${phase.label} tasks`}>
								{#each phase.tasks as task (task.key)}
									<li class="flex items-start gap-2 text-xs">
										<span
											class={`mt-1.5 size-2 shrink-0 rounded-full ${conditionDotClass(statusCondition(task.status))}`}
										></span>
										<span class="min-w-0 flex-1">
											<span class="text-foreground block truncate capitalize">{task.label}</span>
											<span class="text-muted-foreground">
												{runLabel(task.status)}
												{#if task.attempt}
													· Attempt {task.attempt}{/if}
												{#if task.required === false}
													· Optional{/if}
											</span>
											{#if task.error}
												<span class="text-destructive mt-0.5 block">{task.error}</span>
											{/if}
										</span>
									</li>
								{/each}
							</ul>
						{/if}

						{#if phase.warningCount}
							<p
								class="mt-2 flex items-center gap-1.5 pl-5 text-xs text-amber-600 dark:text-amber-400"
							>
								<TriangleAlert class="size-3.5" />
								{phase.warningCount} warning{phase.warningCount === 1 ? '' : 's'}
							</p>
						{/if}
						{#if phase.error}
							<p class="text-destructive mt-2 rounded bg-red-500/5 px-2 py-1.5 text-xs">
								{phase.error}
							</p>
						{/if}
					</li>
				{/each}
			</ol>
		</div>
	</aside>
{/if}
