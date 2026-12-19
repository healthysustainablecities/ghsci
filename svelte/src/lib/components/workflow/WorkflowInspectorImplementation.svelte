<script lang="ts">
	import type { Snippet } from 'svelte';
	import {
		Ban,
		ChevronRight,
		Circle,
		CircleCheck,
		CircleMinus,
		CircleX,
		Clock,
		Database,
		Download,
		TriangleAlert,
		X
	} from '@lucide/svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { cn } from '#lib/utils.js';
	import { conditionDotClass, conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import {
		phaseHalted,
		phaseState,
		runDuration,
		runTimes,
		blockStatus,
		taskGroups,
		taskStatus,
		type TaskBlock,
		type TaskIcon,
		type WorkflowPhaseView,
		type WorkflowTaskView
	} from './model';
	import { SvelteMap } from 'svelte/reactivity';

	const MUTED_TONE = 'text-muted-foreground/70';
	const ICON_TONES: Record<Exclude<TaskIcon, 'running'>, string> = {
		done: conditionTextClass('ok'),
		cached: conditionTextClass('ok'),
		download: conditionTextClass('busy'),
		failed: conditionTextClass('error'),
		queued: MUTED_TONE,
		waiting: MUTED_TONE,
		skipped: MUTED_TONE,
		cancelled: MUTED_TONE
	};

	// Families the reader opened or closed; any other follows whether it is
	// running now.
	const expanded = new SvelteMap<string, boolean>();
	function isOpen(block: TaskBlock, halted: boolean): boolean {
		return (
			expanded.get(block.key) ?? (!halted && block.tasks.some((task) => task.status === 'running'))
		);
	}

	const ICONS = {
		done: CircleCheck,
		download: Download,
		queued: Circle,
		waiting: Clock,
		cached: Database,
		failed: CircleX,
		skipped: CircleMinus,
		cancelled: Ban
	} as const;

	const uid = $props.id();
	let {
		open,
		title = 'Workflow',
		summary,
		phases,
		onClose,
		embedded = false,
		children
	}: {
		open: boolean;
		title?: string;
		summary: string;
		phases: ReadonlyArray<WorkflowPhaseView>;
		onClose: () => void;
		/** Only the phase rows: no panel chrome, no header, filling its parent. The
		 *  run log hosts it. */
		embedded?: boolean;
		/** Rendered above the phase list. The caller owns whatever needs project
		 *  context — failure diagnostics, say — so this component stays
		 *  presentational and never learns about projects or run ids. */
		children?: Snippet;
	} = $props();

	function phaseProgress(phase: WorkflowPhaseView): number | null {
		return phase.stepsTotal ? ((phase.stepsDone ?? 0) / phase.stepsTotal) * 100 : null;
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
		if (open && !embedded && event.key === 'Escape') onClose();
	}
</script>

<svelte:window onkeydown={handleKeydown} />

{#if open}
	<aside
		id={embedded ? undefined : 'workflow-inspector'}
		class={embedded
			? 'flex min-h-0 flex-1 flex-col'
			: 'bg-card text-card-foreground absolute inset-0 z-30 flex min-h-0 flex-col border-l sm:static sm:w-96 sm:shrink-0'}
		aria-label={`${title} details`}
		data-testid={embedded ? 'workflow-inspector-embedded' : 'workflow-inspector'}
	>
		{#if !embedded}
			<header class="flex shrink-0 items-start justify-between gap-4 border-b px-4 py-3">
				<div class="min-w-0">
					<h2 class="text-base font-semibold">{title}</h2>
					<!-- Wraps rather than truncates, so a long summary is never cut mid-word. -->
					<p class="text-muted-foreground mt-0.5 text-sm">
						{summary}.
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
		{/if}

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
										{m.run_step({ done: phase.stepsDone ?? 0, total: phase.stepsTotal ?? 0 })}
									</span>
								</div>
								<Progress value={phaseProgress(phase)} />
							</div>
						{:else if phase.stepsTotal || elapsed}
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
									phase.stepsTotal
										? m.run_step({ done: phase.stepsDone ?? 0, total: phase.stepsTotal })
										: null,
									elapsed
								]
									.filter(Boolean)
									.join(' · ')}
							</p>
						{/if}

						{#if phase.tasks?.length}
							<div class="mt-2 space-y-3 border-t pt-2 pl-5">
								{#each taskGroups(phase.tasks) as block (block.key)}
									{#if block.family}
										{@const summary = blockStatus(block.tasks, now, phaseHalted(phase))}
										{@const open = isOpen(block, phaseHalted(phase))}
										<!-- An indicator family collapses to one row, like a job in a CI
											 run: its status, and how far it has got or how long it took.
											 The family running now is open; the rest open on request. -->
										<div>
											<button
												type="button"
												class="hover:bg-accent -mx-1.5 flex w-[calc(100%+0.75rem)] items-center gap-2 rounded-md px-1.5 py-1 text-left text-xs"
												aria-expanded={open}
												onclick={() => expanded.set(block.key, !open)}
											>
												<ChevronRight
													class={`text-muted-foreground size-3.5 shrink-0 transition-transform ${open ? 'rotate-90' : ''}`}
													aria-hidden="true"
												/>
												{@render taskIcon(summary.icon)}
												<span class="min-w-0 flex-1 truncate font-medium">{block.title}</span>
												<span class="text-muted-foreground shrink-0 tabular-nums">
													{summary.text}
												</span>
											</button>
											{#if open}
												<ul
													class="mt-1 space-y-1.5 pl-5"
													aria-label={`${phase.label} ${block.title}`}
												>
													{#each block.tasks as task (task.key)}
														{@render taskRow(task, phaseHalted(phase))}
													{/each}
												</ul>
											{/if}
										</div>
									{:else}
										<div>
											{#if block.title}
												<!-- A stage reads as a step of the run: its number, its name
													 and how far it has got. -->
												<div class="mb-1.5 flex items-baseline justify-between gap-2">
													<h3
														id={`${uid}-${phase.key}-${block.key}`}
														class="text-muted-foreground text-2xs font-semibold tracking-wide uppercase"
													>
														{block.stage ? `${block.stage} · ${block.title}` : block.title}
													</h3>
													{#if block.stage}
														<span class="text-muted-foreground text-2xs tabular-nums">
															{m.run_stage_count({
																done: block.tasks.filter((task) => task.status === 'succeeded')
																	.length,
																total: block.tasks.length
															})}
														</span>
													{/if}
												</div>
											{/if}
											<ul
												class="space-y-1.5"
												aria-labelledby={block.title
													? `${uid}-${phase.key}-${block.key}`
													: undefined}
												aria-label={block.title ? undefined : `${phase.label} tasks`}
											>
												{#each block.tasks as task (task.key)}
													{@render taskRow(task, phaseHalted(phase))}
												{/each}
											</ul>
										</div>
									{/if}
								{/each}
							</div>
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

{#snippet taskRow(task: WorkflowTaskView, halted: boolean)}
	{@const status = taskStatus(task, now, halted)}
	<li class="text-xs">
		<div class="flex items-start gap-2">
			{@render taskIcon(status.icon)}
			<!-- No `capitalize`: these labels are written, not derived from a
				 node_ref, and that class title-cased every word of them. -->
			<span
				class={`min-w-0 flex-1 truncate ${['pending', 'ready', 'skipped'].includes(task.status) ? 'text-muted-foreground' : 'text-foreground'}`}
			>
				{task.label}
			</span>
			<!-- One status vocabulary, right-aligned: the time a step took, the bytes
				 of a download arriving, or why it has not started. No `required`
				 badge — it says what a failure would do to the phase, and the phase
				 row already shows what it did. -->
			<span class="text-muted-foreground shrink-0 tabular-nums" title={runTimes(task)}>
				{status.text}
			</span>
		</div>
		{#if status.percent !== undefined}
			<Progress
				value={status.percent}
				class="mt-1 ml-5.5 h-1 w-auto"
				aria-label={`${task.label} download`}
			/>
		{/if}
		<!-- The raw error is for an operator, not the reader: the status already
			 says the step stopped, and the failure card above says why in plain
			 words. A skipped step says what it waited for. -->
		{#if task.error}
			<div class="text-muted-foreground mt-0.5 ml-5.5">
				{#if task.status === 'skipped'}
					<span class="block">An earlier step stopped, so this one did not run.</span>
				{/if}
				<details>
					<summary class="cursor-pointer select-none">Technical details</summary>
					<span class="block break-words">{task.error}</span>
				</details>
			</div>
		{/if}
	</li>
{/snippet}

{#snippet taskIcon(icon: TaskIcon)}
	<!-- One tone per kind of status, from the app's condition tokens: running and
		 downloading are the busy blue the top bar's spinner uses. -->
	{#if icon === 'running'}
		<Spinner class={`mt-px size-3.5 shrink-0 ${conditionTextClass('busy')}`} aria-hidden="true" />
	{:else}
		{@const Icon = ICONS[icon]}
		<Icon class={`mt-px size-3.5 shrink-0 ${ICON_TONES[icon]}`} aria-hidden="true" />
	{/if}
{/snippet}
