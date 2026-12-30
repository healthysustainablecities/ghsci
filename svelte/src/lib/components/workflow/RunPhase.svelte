<script lang="ts">
	// One phase of a run: a line that says what it did, and its steps on request. While it
	// runs, the steps going now are always shown. A command repeats this phase alone.
	import {
		Ban,
		ChevronRight,
		Circle,
		CircleCheck,
		CircleEqual,
		CircleMinus,
		CircleX,
		Clock,
		Download,
		RotateCw
	} from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { conditionTextClass } from '#lib/components/ui/status-pill/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatDate } from '#lib/utils.js';
	import { leftOut } from '#lib/workflow/runStatus.js';
	import { SvelteSet } from 'svelte/reactivity';
	import ConditionIcon from './ConditionIcon.svelte';
	import {
		blockStatus,
		phaseHalted,
		phaseLine,
		phaseState,
		runDuration,
		runTimes,
		showsDuration,
		taskGroups,
		taskStatus,
		type TaskIcon,
		type WorkflowPhaseView,
		type WorkflowTaskView
	} from './model';

	let {
		phase,
		now,
		onRerun = null
	}: { phase: WorkflowPhaseView; now: number; onRerun?: (() => void) | null } = $props();

	const ICONS = {
		done: CircleCheck,
		cached: CircleEqual,
		download: Download,
		queued: Circle,
		waiting: Clock,
		failed: CircleX,
		skipped: CircleMinus,
		cancelled: Ban
	} as const;
	const TONES: Partial<Record<TaskIcon, string>> = {
		done: conditionTextClass('ok'),
		cached: conditionTextClass('ok'),
		download: conditionTextClass('busy'),
		failed: conditionTextClass('error')
	};

	const uid = $props.id();
	let open = $state(false);
	const families = new SvelteSet<string>();

	const tasks = $derived(phase.tasks ?? []);
	const halted = $derived(phaseHalted(phase));
	const condition = $derived(leftOut(phase) ? 'attention' : phaseState(phase).condition);
	const line = $derived(phaseLine(phase));
	/** The day it ran, where the run shown did not include it and only its result stands. */
	const before = $derived(phase.inRun === false && phase.completedAt);
	const took = $derived(showsDuration(phase) ? runDuration(phase, now) : null);
	const going = $derived(
		condition === 'busy' && !open ? tasks.filter((task) => task.status === 'running') : []
	);
</script>

{#snippet face()}
	<ConditionIcon {condition} />
	<span class="min-w-0 flex-1">
		<span class="block truncate text-sm font-medium">{phase.label}</span>
		{#if line}<span class="text-muted-foreground block text-xs">{line}</span>{/if}
		{#if before}
			<span class="text-muted-foreground block text-xs">
				{m.phase_from_earlier({ date: formatDate(before) })}
			</span>
		{/if}
	</span>
	{#if took}
		<span class="text-muted-foreground shrink-0 text-xs tabular-nums" title={runTimes(phase)}>
			{took}
		</span>
	{/if}
{/snippet}

<div class="flex items-center gap-1">
	{#if tasks.length}
		<button
			type="button"
			aria-expanded={open}
			aria-controls="{uid}-steps"
			onclick={() => (open = !open)}
			class="hover:bg-accent focus-visible:ring-ring -ml-1.5 flex min-h-11 min-w-0 flex-1 items-center gap-2.5 rounded-lg px-1.5 py-1 text-left outline-hidden focus-visible:ring-2"
		>
			{@render face()}
			<ChevronRight
				class={['text-muted-foreground size-4 shrink-0 transition-transform', open && 'rotate-90']}
				aria-hidden="true"
			/>
		</button>
	{:else}
		<div class="flex min-h-11 min-w-0 flex-1 items-center gap-2.5 py-1">{@render face()}</div>
	{/if}
	{#if onRerun && phase.action}
		<Button
			variant="ghost"
			size="icon-sm"
			disabled={phase.action.disabled}
			aria-label={phase.action.label}
			title={[phase.action.label, phase.action.hint].filter(Boolean).join('. ')}
			onclick={onRerun}
		>
			<RotateCw class="size-3.5" aria-hidden="true" />
		</Button>
	{/if}
</div>

{#if going.length}
	<ul class="mb-2 ml-6.5 space-y-1">
		{#each going.slice(0, 3) as task (task.key)}{@render row(task)}{/each}
	</ul>
{/if}

<div id="{uid}-steps" hidden={!open} class="mb-2 ml-6.5 space-y-2">
	{#if open}
		{#each taskGroups(tasks) as block (block.key)}
			{#if block.family}
				{const summary = $derived(blockStatus(block.tasks, now, halted))}
				{const shown = $derived(families.has(block.key))}
				<div>
					<button
						type="button"
						aria-expanded={shown}
						onclick={() => (shown ? families.delete(block.key) : families.add(block.key))}
						class="hover:bg-accent focus-visible:ring-ring -mx-1.5 flex min-h-7 w-[calc(100%+0.75rem)] items-center gap-2 rounded-md px-1.5 text-left text-xs outline-hidden focus-visible:ring-2 pointer-coarse:min-h-11"
					>
						{@render icon(summary.icon)}
						<span class="min-w-0 flex-1 truncate font-medium">{block.title}</span>
						<span class="text-muted-foreground shrink-0 tabular-nums">{summary.text}</span>
						<ChevronRight
							class={[
								'text-muted-foreground size-3.5 shrink-0 transition-transform',
								shown && 'rotate-90'
							]}
							aria-hidden="true"
						/>
					</button>
					{#if shown}
						<ul class="mt-1 space-y-1.5 pl-5.5" aria-label={block.title}>
							{#each block.tasks as task (task.key)}{@render row(task)}{/each}
						</ul>
					{/if}
				</div>
			{:else}
				<div>
					{#if block.title}
						<p id="{uid}-{block.key}" class="text-muted-foreground mb-1 text-xs">{block.title}</p>
					{/if}
					<ul
						class="space-y-1.5"
						aria-labelledby={block.title ? `${uid}-${block.key}` : undefined}
						aria-label={block.title ? undefined : phase.label}
					>
						{#each block.tasks as task (task.key)}{@render row(task)}{/each}
					</ul>
				</div>
			{/if}
		{/each}
	{/if}
</div>

{#snippet row(task: WorkflowTaskView)}
	{const status = $derived(taskStatus(task, now, halted))}
	<li class="text-xs">
		<div class="flex items-start gap-2">
			{@render icon(status.icon)}
			<span
				class={[
					'min-w-0 flex-1 break-words',
					['pending', 'ready', 'skipped'].includes(task.status) && 'text-muted-foreground'
				]}
			>
				{task.label}
			</span>
			<span class="text-muted-foreground shrink-0 tabular-nums" title={runTimes(task)}>
				{status.text}
			</span>
		</div>
		{#if status.percent !== undefined}
			<Progress value={status.percent} class="mt-1 ml-5.5 h-1 w-auto" aria-label={task.label} />
		{/if}
	</li>
{/snippet}

{#snippet icon(name: TaskIcon)}
	{#if name === 'running'}
		<Spinner class="mt-px size-3.5 shrink-0 {conditionTextClass('busy')}" aria-hidden="true" />
	{:else}
		{const Icon = $derived(ICONS[name])}
		<Icon
			class="mt-px size-3.5 shrink-0 {TONES[name] ?? 'text-muted-foreground/70'}"
			aria-hidden="true"
		/>
	{/if}
{/snippet}
