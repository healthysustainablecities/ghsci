<script lang="ts">
	import type { Snippet } from 'svelte';
	import { TriangleAlert, X } from '@lucide/svelte';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { cn } from '#lib/utils.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import {
		downloadAmount,
		downloadInFlight,
		downloadPercent,
		phaseState,
		runDuration,
		runTimes,
		type WorkflowPhaseView
	} from './model';
	import { runLabel, statusCondition } from '#lib/workflow/vocabulary.js';

	let {
		open,
		title = 'Workflow',
		summary,
		phases,
		onClose,
		children
	}: {
		open: boolean;
		title?: string;
		summary: string;
		phases: ReadonlyArray<WorkflowPhaseView>;
		onClose: () => void;
		/** Rendered above the phase list. The caller owns whatever needs project
		 *  context — failure diagnostics, say — so this component stays
		 *  presentational and never learns about projects or run ids. */
		children?: Snippet;
	} = $props();

	function phaseProgress(phase: WorkflowPhaseView): number | null {
		return phase.tasksTotal ? ((phase.tasksSucceeded ?? 0) / phase.tasksTotal) * 100 : null;
	}

	// Only the running rows need a ticking clock; a settled duration is fixed, and
	// the panel is closed most of the time. Same 1s tick as the status bar, kept
	// local rather than shared so it exists only while it is watched. A phase can
	// be running before its task rows arrive, so its own status counts too.
	const anyRunning = $derived(
		phases.some(
			(phase) =>
				phase.status === 'running' || phase.tasks?.some((task) => task.status === 'running')
		)
	);
	let now = $state(Date.now());
	$effect(() => {
		if (!open || !anyRunning) return;
		const tick = setInterval(() => (now = Date.now()), 1000);
		return () => clearInterval(tick);
	});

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
					{@const elapsed = runDuration(phase, now)}
					<li class="relative rounded-lg border px-3 py-2.5">
						<!-- No run button per row: the workflow bar's menu is the one place a
							 run starts, so a stopped run never offers three buttons that look
							 different and do overlapping things. -->
						<div class="flex min-w-0 items-start gap-2.5">
							<div class="flex flex-col items-center pt-1">
								<span class={`size-2.5 rounded-full ${conditionDotClass(state.condition)}`}></span>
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

						{#if phase.status === 'running' || phase.status === 'ready'}
							<div class="mt-2 pl-5">
								<div class="mb-1 flex justify-between text-xs">
									<span class="text-muted-foreground tabular-nums" title={runTimes(phase)}>
										{elapsed ? `Phase progress · ${elapsed}` : 'Phase progress'}
									</span>
									<span class="text-muted-foreground tabular-nums">
										{phase.tasksSucceeded ?? 0} of {phase.tasksTotal ?? 0} tasks
									</span>
								</div>
								<Progress value={phaseProgress(phase)} />
							</div>
						{:else if phase.tasksTotal || elapsed}
							<!-- The phase's own total, which only its rows carried before: a user
								 asking "how long did preparing the data take?" had to add up eight
								 task durations, and any gap between them went missing. Joined in
								 one text run rather than assembled from spans — a separator that
								 is markup cannot be read, searched, or copied as one line. -->
							<p
								class="text-muted-foreground mt-1 pl-5 text-xs tabular-nums"
								title={runTimes(phase)}
							>
								{[
									phase.tasksTotal
										? `${phase.tasksSucceeded ?? 0} of ${phase.tasksTotal} tasks completed`
										: null,
									elapsed
								]
									.filter(Boolean)
									.join(' · ')}
							</p>
						{/if}

						{#if phase.tasks?.length}
							<ul class="mt-2 space-y-1 border-t pt-2 pl-5" aria-label={`${phase.label} tasks`}>
								{#each phase.tasks as task (task.key)}
									{@const duration = runDuration(task, now)}
									{@const download = downloadInFlight(task)}
									<li class="flex items-start gap-2 text-xs">
										<span
											class={`mt-1.5 size-2 shrink-0 rounded-full ${conditionDotClass(statusCondition(task.status))}`}
										></span>
										<span class="min-w-0 flex-1">
											<!-- No `capitalize`: these labels are written, not derived from a
												 node_ref, and that class title-cased every word of them. -->
											<span class="text-foreground block truncate">{task.label}</span>
											<span class="text-muted-foreground" title={runTimes(task)}>
												{download ? 'Downloading' : runLabel(task.status)}
												{#if duration}
													· <span class="tabular-nums">{duration}</span>{/if}
												<!-- A retry is worth saying; "Attempt 1" is every row saying
													 nothing at all. -->
												{#if (task.attempt ?? 0) > 1}
													· Attempt {task.attempt}{/if}
												<!-- No `required` badge. It says what a failure would do to the
													 PHASE, and the phase row above already shows what it did:
													 "Optional" on a succeeded row restated the task's kind (every
													 indicator task is non-required), and on a failed row it
													 narrated an outcome the reader can see. Nothing to add until
													 `is_critical` makes some indicators required — then the fact
													 worth printing is on the REQUIRED one, before it fails. -->
											</span>
											{#if download}
												{@const percent = downloadPercent(download)}
												<!-- A source download can take minutes on a first run, and a clock alone
													 read as stuck. Only the step's own row says so; the bar keeps its tally. -->
												<span class="mt-1 block">
													<Progress
														value={percent}
														class="h-1"
														aria-label={`${task.label} download`}
													/>
													<span
														class="text-muted-foreground mt-0.5 flex justify-between tabular-nums"
													>
														<span>{downloadAmount(download)}</span>
														{#if percent !== null}<span>{percent}%</span>{/if}
													</span>
													<span class="text-muted-foreground block"
														>Downloaded once. Later runs reuse it.</span
													>
												</span>
											{/if}
											<!-- The raw error is for an operator, not the reader: the status
												 already says the step stopped, and the failure card above says
												 why in plain words. A skipped step says what it waited for. -->
											{#if task.error}
												{#if task.status === 'skipped'}
													<span class="text-muted-foreground mt-0.5 block">
														An earlier step stopped, so this one did not run.
													</span>
												{/if}
												<details class="text-muted-foreground mt-0.5">
													<summary class="cursor-pointer select-none">Technical details</summary>
													<span class="block break-words">{task.error}</span>
												</details>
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
						<!-- The phase's error repeats its failing task's; it is shown only when
							 no task row carries one, and then collapsed like theirs. -->
						{#if phase.error && !phase.tasks?.some((task) => task.error)}
							<details class="text-muted-foreground mt-2 pl-5 text-xs">
								<summary class="cursor-pointer select-none">Technical details</summary>
								<span class="block break-words">{phase.error}</span>
							</details>
						{/if}
					</li>
				{/each}
			</ol>
		</div>
	</aside>
{/if}
