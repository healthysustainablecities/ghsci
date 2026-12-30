<script lang="ts">
	// The run in full, beside the page it is about. From the top: whether the results can be
	// used, what each phase did, what went wrong and what to do about it, the earlier runs.
	// Beside the page where there is room, over it where there is not and on the Overview,
	// whose layout follows the window; on a phone, a sheet from the bottom.
	import { ChevronLeft, ChevronRight, Trash2, X } from '@lucide/svelte';
	import { page } from '$app/state';
	import { lastFailure } from '#lib/api/lastFailure.svelte.js';
	import { workflowRunDetailQuery, type WorkflowState } from '#lib/api/workflow.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import * as Sheet from '#lib/components/ui/sheet/index.js';
	import { LoadingState } from '#lib/components/ui/loading-state/index.js';
	import { fromSummary, runProgress } from '#lib/workflow/progress.js';
	import { activeProjectSection, projectSectionHref } from '#lib/nav/sections.js';
	import * as m from '#lib/paraglide/messages.js';
	import { WIDE_SCREEN } from '#lib/utils.js';
	import { clock } from '#lib/workflow/clock.svelte.js';
	import { BESIDE, currentRun, RUN_DETAILS } from '#lib/workflow/currentRun.svelte.js';
	import type { ProjectRun } from '#lib/workflow/projectRun.svelte.js';
	import { isExecuting } from '#lib/workflow/phase.js';
	import { leftOut, runOutcome } from '#lib/workflow/runStatus.js';
	import { untrack } from 'svelte';
	import { toast } from 'svelte-sonner';
	import { MediaQuery } from 'svelte/reactivity';
	import ConditionIcon from './ConditionIcon.svelte';
	import { runPurpose, runSpan, stamp } from './model';
	import PhaseProblems from './PhaseProblems.svelte';
	import RunNotifySwitch from './RunNotifySwitch.svelte';
	import RunPhase from './RunPhase.svelte';

	let { run: given, inert = false }: { run: ProjectRun; inert?: boolean } = $props();
	// One run for as long as this stands (the caller keys it): in the flush that takes a
	// project's run away, what is already queued here must not read an empty one.
	const run = untrack(() => given);

	const wide = new MediaQuery(WIDE_SCREEN, true);
	const roomy = new MediaQuery(BESIDE, true);
	const overview = $derived(activeProjectSection(page.url.pathname, run.projectId) === 'overview');

	// An earlier run being looked at: its own result, and nothing to do but remove it.
	let earlierId = $state<string | null>(null);
	const earlier = workflowRunDetailQuery(
		() => earlierId,
		() => true
	);
	const earlierFailure = lastFailure(earlier);

	const status = $derived(run.status);
	const shown = $derived(
		earlierId ? (run.history.find((one) => one.workflow_run_id === earlierId) ?? null) : run.latest
	);
	const phases = $derived(
		!earlierId ? run.phases : earlier.data ? run.viewOfRun(earlier.data) : []
	);
	/** The phases a run did itself, by its entry in the history, which has no steps. */
	const ownPhases = (one: WorkflowState) =>
		(one.phases ?? [])
			.filter((phase) => phase.in_run)
			.map((phase) => ({
				key: phase.phase_key,
				label: '',
				status: phase.status,
				warningCount: phase.warning_count,
				startedAt: phase.started_at,
				completedAt: phase.completed_at
			}));
	const answer = $derived.by(() => {
		if (!earlierId || !shown)
			return { condition: status.condition, icon: status.icon, answer: status.answer };
		return {
			icon: null,
			...runOutcome(shown.status, phases.length ? phases : ownPhases(shown))
		};
	});
	/** The run's purpose, date and duration, or how far it is. */
	const about = $derived.by(() => {
		if (!shown) return '';
		const own = ownPhases(shown);
		const { start, took } = runSpan(own);
		const going = !earlierId && run.running;
		const at = own.findIndex(isExecuting);
		return [
			runPurpose(shown),
			going && at >= 0 ? m.run_phase_of({ index: at + 1, total: own.length }) : null,
			start === null ? null : stamp(start),
			!going && took && (shown.status === 'succeeded' ? took : m.run_took_stopped({ time: took })),
			going &&
				!(status.ask?.kind === 'cancel' && status.ask.disabled) &&
				m.overview_running_detail()
		]
			.filter(Boolean)
			.join(' · ');
	});
	const progress = $derived(
		!earlierId && run.running && shown ? runProgress((shown.phases ?? []).map(fromSummary)) : null
	);
	const lines = $derived(
		earlierId
			? []
			: [
					run.notice?.kind === 'offline' || run.notice?.kind === 'capacity'
						? run.notice.text
						: null,
					!run.running &&
					run.latest?.status === 'failed' &&
					!phases.some(({ status }) => status === 'failed')
						? (run.latest.error ?? null)
						: null,
					run.setup && !run.running ? m.run_setup_required({ setting: run.setup.label }) : null,
					status.also,
					...run.changed,
					status.condition !== 'none' || run.latest || run.running || run.notice
						? null
						: m.run_never_hint(),
					run.seen
				].filter((line): line is string => !!line)
	);
	const others = $derived(
		run.history.filter((one) => one.workflow_run_id !== run.latest?.workflow_run_id)
	);
	const canAct = $derived(!overview && run.notice?.kind !== 'offline');
	/** Null where nothing can be done from here. */
	const actor = $derived(earlierId || !canAct ? null : run);
	/** On a phone the status in the top bar has no room for it. */
	const ask = $derived(actor && !wide.current && status.ask?.kind !== 'cancel' ? status.ask : null);

	let heading = $state<HTMLElement>();
	function show(id: string | null): void {
		earlierId = id;
		heading?.focus();
	}
	// On opening, and when asked for again while an earlier run is on screen.
	$effect(() => {
		void currentRun.asked;
		untrack(() => show(null));
	});

	// Removing the earlier run on screen, or with none on screen all that can go.
	const removable = $derived(others.filter((one) => one.removable));
	let confirming = $state(false);
	let removing = $state(false);
	async function remove(): Promise<void> {
		const id = earlierId;
		removing = true;
		const removed = await run.removeEarlier(id ?? undefined);
		removing = false;
		if (!removed) return;
		toast.success(id ? m.run_removed() : m.run_removed_all());
		// Unless the reader has gone elsewhere since. The button they pressed is gone too.
		if (earlierId === id) show(null);
	}

	const back = (event: Event) => {
		event.preventDefault();
		document.getElementById(RUN_DETAILS)?.focus();
	};
</script>

{#if wide.current}
	<!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
	<section
		{inert}
		aria-label={m.run_details_title()}
		data-testid="run-panel"
		onkeydown={(event) => {
			if (event.key === 'Escape' && !event.defaultPrevented) currentRun.close();
		}}
		class={[
			'bg-card text-card-foreground z-40 flex w-100 max-w-full shrink-0 flex-col border-l',
			!(roomy.current && !overview) && 'absolute inset-y-0 right-0 shadow-xl'
		]}
	>
		{@render body()}
	</section>
{:else}
	<Sheet.Root bind:open={() => true, (open) => !open && currentRun.close()}>
		<Sheet.Content
			class="flex flex-col overflow-hidden px-0 pb-0"
			data-testid="run-panel"
			onOpenAutoFocus={(event: Event) => {
				event.preventDefault();
				heading?.focus();
			}}
			onCloseAutoFocus={back}
		>
			<Sheet.Title class="sr-only">{m.run_details_title()}</Sheet.Title>
			{@render body()}
		</Sheet.Content>
	</Sheet.Root>
{/if}

<ConfirmDialog
	bind:open={confirming}
	title={earlierId ? m.run_remove_title() : m.run_remove_all_title()}
	description={earlierId
		? `${about}. ${m.run_remove_text()}`
		: [m.run_remove_all_text(), removable.length < others.length && m.run_remove_all_kept()]
				.filter(Boolean)
				.join(' ')}
	confirmLabel={m.run_remove_confirm()}
	onconfirm={() => void remove()}
/>

{#snippet body()}
	<div class="flex shrink-0 items-center justify-between pt-1.5 pr-2 pl-4">
		{#if earlierId}
			<Button variant="ghost" size="sm" class="-ml-2.5" onclick={() => show(null)}>
				<ChevronLeft aria-hidden="true" />
				{m.run_log_latest()}
			</Button>
		{:else}
			<span class="text-muted-foreground text-xs">
				{run.latest ? m.run_log_latest() : m.run_details_title()}
			</span>
		{/if}
		<Button
			variant="ghost"
			size="icon-sm"
			aria-label={m.run_details_close()}
			onclick={currentRun.close}
		>
			<X aria-hidden="true" />
		</Button>
	</div>

	<div class="shrink-0 space-y-1 border-b px-4 pb-3">
		<h2
			bind:this={heading}
			tabindex="-1"
			class="flex items-start gap-2 text-base leading-snug font-semibold outline-hidden"
		>
			<span class="mt-0.5"><ConditionIcon condition={answer.condition} icon={answer.icon} /></span>
			{answer.answer}
		</h2>
		{#if about}<p class="text-muted-foreground text-xs tabular-nums">{about}</p>{/if}
		{#if progress && status.percent !== null}
			<div class="bg-muted my-2 h-1 overflow-hidden rounded-full" aria-hidden="true">
				<div
					class="bg-busy-foreground/70 h-full transition-[width] duration-500"
					style:width="{status.percent}%"
				></div>
			</div>
		{/if}
		{#each lines as line (line)}<p class="text-sm">{line}</p>{/each}
		{#if ask?.kind === 'link'}
			<Button class="mt-2 w-full" href={ask.href} onclick={currentRun.leave}>{ask.label}</Button>
		{:else if ask}
			<Button class="mt-2 w-full" disabled={ask.disabled} onclick={() => void run.act(ask.kind)}>
				{ask.label}
			</Button>
		{/if}
	</div>

	<div class="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-2">
		{#if earlierId && !earlier.data}
			{#if earlierFailure.current}
				<p class="text-muted-foreground py-2 text-sm">{m.run_earlier_failed()}</p>
			{:else}
				<LoadingState size="inline" class="my-2" message={m.run_earlier_loading()} />
			{/if}
		{:else}
			<ol class={['divide-y', run.notice?.kind === 'offline' && !earlierId && 'opacity-60']}>
				{#each phases as phase (`${earlierId}/${phase.key}`)}
					<li class="py-0.5">
						<RunPhase
							{phase}
							now={clock.now}
							onRerun={actor && status.canRerunPhase && run.stuckPhase !== phase.key
								? () => void run.rerunPhase(phase.key)
								: null}
						/>
						{#if phase.status === 'failed' || leftOut(phase)}
							<PhaseProblems {phase} run={actor} />
						{/if}
					</li>
				{/each}
			</ol>
		{/if}

		{#if !earlierId && others.length}
			<div class="mt-3 flex items-center justify-between border-t pt-2">
				<h3 class="text-muted-foreground text-xs font-medium">{m.run_earlier()}</h3>
				{#if canAct}
					<Button
						variant="ghost"
						size="sm"
						class="text-muted-foreground -mr-2.5"
						disabled={removing || !removable.length}
						onclick={() => (confirming = true)}
					>
						{m.run_remove_all()}
					</Button>
				{/if}
			</div>
			<ul data-testid="earlier-runs">
				{#each others as one (one.workflow_run_id)}
					{const own = $derived(ownPhases(one))}
					{const span = $derived(runSpan(own))}
					{const outcome = $derived(runOutcome(one.status, own))}
					<li>
						<button
							type="button"
							onclick={() => show(one.workflow_run_id)}
							class="hover:bg-accent focus-visible:ring-ring -mx-1.5 flex min-h-11 w-[calc(100%+0.75rem)] items-center gap-2.5 rounded-lg px-1.5 py-1 text-left outline-hidden focus-visible:ring-2"
						>
							<ConditionIcon condition={outcome.condition} />
							<span class="min-w-0 flex-1">
								<span class="block truncate text-sm">{runPurpose(one)}</span>
								<span class="text-muted-foreground block text-xs tabular-nums">
									{[
										span.start === null ? null : stamp(span.start),
										!one.removable && m.run_in_use()
									]
										.filter(Boolean)
										.join(' · ')}
									<span class="sr-only">{outcome.answer}</span>
								</span>
							</span>
							<span class="text-muted-foreground shrink-0 text-xs tabular-nums">{span.took}</span>
							<ChevronRight class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
						</button>
					</li>
				{/each}
			</ul>
		{/if}
	</div>

	{#if earlierId}
		{#if canAct && shown}
			<div class="shrink-0 border-t px-4 py-3">
				{#if others.find((one) => one.workflow_run_id === earlierId)?.removable}
					<Button variant="outline" disabled={removing} onclick={() => (confirming = true)}>
						<Trash2 aria-hidden="true" />
						{m.run_remove()}
					</Button>
				{:else}
					<p class="text-muted-foreground text-xs">{m.run_remove_refused()}</p>
				{/if}
			</div>
		{/if}
	{:else if overview || (actor && run.running)}
		<div class="flex shrink-0 flex-col gap-2 border-t px-4 py-3">
			{#if overview}
				<Button
					variant="outline"
					class="self-start"
					href={projectSectionHref(run.projectId, 'analysis')}
					onclick={currentRun.leave}
				>
					{m.run_open_analysis()}
				</Button>
			{:else}
				<RunNotifySwitch />
			{/if}
			<!-- On every page: below 1280 px the top bar has no Cancel. -->
			{#if status.ask?.kind === 'cancel'}
				<Button
					variant="outline"
					class="self-end"
					disabled={status.ask.disabled}
					onclick={() => void run.act('cancel')}
				>
					{status.ask.disabled ? status.ask.label : m.run_cancel()}
				</Button>
			{/if}
		</div>
	{:else if actor && status.canCheckUpdates}
		<div class="shrink-0 space-y-2 border-t px-4 py-3">
			<p class="text-muted-foreground text-xs">{m.run_newer_hint()}</p>
			<Button variant="outline" size="sm" onclick={() => void run.getNewerData()}>
				{m.run_newer()}
			</Button>
		</div>
	{/if}
{/snippet}
