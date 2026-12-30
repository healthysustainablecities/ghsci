<script lang="ts">
	// What stopped a phase, or what it left out: one block for each cause, with the action
	// that can help. The raw error is folded: it is for whoever repairs the server. Running
	// again is not offered here, as the run's status offers it wherever it may help.
	import { RotateCw } from '@lucide/svelte';
	import {
		byCause,
		failedStepsOf,
		failurePresentation,
		runDiagnosticsQuery,
		technicalDetails,
		type FailedStep,
		type FailurePresentation
	} from '#lib/api/diagnostics.js';
	import { emailReportUrl } from '#lib/beta/report.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import { CopyButton } from '#lib/components/ui/copy-button/index.js';
	import { settingLink } from '#lib/settings/registry.js';
	import * as m from '#lib/paraglide/messages.js';
	import { currentRun } from '#lib/workflow/currentRun.svelte.js';
	import type { ProjectRun } from '#lib/workflow/projectRun.svelte.js';
	import { loaderStepName, sentenceCase } from '#lib/workflow/vocabulary.js';
	import type { WorkflowPhaseView } from './model';

	let {
		phase,
		run
	}: {
		phase: WorkflowPhaseView;
		/** The run to act on; null where nothing can be done from here. */
		run: ProjectRun | null;
	} = $props();

	const NAMED = 5;

	const diagnostics = runDiagnosticsQuery(() => phase.runId ?? null);
	const root = $derived(diagnostics.data?.root_incident ?? null);
	const causes = $derived(byCause(failedStepsOf(diagnostics.data)));
	const unread = $derived(!phase.runId || diagnostics.isError);

	const labels = $derived(new Map(phase.tasks?.map((task) => [task.key, task.label])));
	/** As the phase's own rows name it. */
	const stepName = (step: FailedStep) =>
		labels.get(step.node_ref) ??
		(step.node_ref.includes('.') ? loaderStepName(step.node_ref) : sentenceCase(step.node_ref));

	/** A known cause has a title; of any other, only the steps are known. */
	function title(steps: FailedStep[], shown: FailurePresentation): string {
		const [step] = steps;
		if (
			step.from_run_root ||
			step.error_code === 'earth_engine_unavailable' ||
			(shown.action !== 'retry' && step.incident_id !== null)
		)
			return shown.title;
		return steps.length > 1
			? m.problem_steps_failed({ count: steps.length })
			: m.problem_step_failed({ step: stepName(step) });
	}
	function stepList(steps: FailedStep[]): string {
		const named = steps.slice(0, NAMED).map(stepName).join(', ');
		const rest = steps.length - NAMED;
		return m.problem_steps({
			steps: rest > 0 ? `${named} ${m.problem_more({ count: rest })}` : named
		});
	}

	/** The first step's lines, then each other error of its block under its own step and
	 *  incident. */
	function detailsOf(steps: FailedStep[]): string[] {
		const [first, ...rest] = steps;
		const lines = technicalDetails(first, root);
		for (const [index, step] of rest.entries()) {
			// Said already by an earlier step of the block.
			if (steps.findIndex((s) => s.technical_summary === step.technical_summary) <= index) continue;
			lines.push(
				...technicalDetails(step, null).filter((line) => !line.startsWith('Error code: '))
			);
		}
		return lines;
	}

	let confirming = $state(false);
</script>

{#each causes as steps (steps[0].task_id)}
	{const shown = $derived(failurePresentation(steps[0]))}
	{const heading = $derived(title(steps, shown))}
	{const details = $derived(detailsOf(steps))}
	<div
		data-testid="run-problem"
		class={[
			'mt-1 mb-2 ml-6.5 space-y-2 rounded-lg px-3 py-2.5 text-sm',
			phase.status === 'failed' ? 'bg-destructive/10' : 'bg-attention/10'
		]}
	>
		<p class={['font-medium', phase.status === 'failed' && 'text-destructive']}>{heading}</p>
		{#if shown.message}<p class="break-words">{shown.message}</p>{/if}
		<!-- Only "This step failed: {step}" already names the step. -->
		{#if steps.length > 1 || heading !== m.problem_step_failed({ step: stepName(steps[0]) })}
			<p class="text-muted-foreground text-xs">{stepList(steps)}</p>
		{/if}

		{#if run && shown.action === 'rebuild'}
			<Button
				size="sm"
				variant="destructive"
				disabled={run.rebuilding}
				loading={run.rebuilding}
				onclick={() => (confirming = true)}
			>
				{#if !run.rebuilding}<RotateCw class="size-3.5" aria-hidden="true" />{/if}
				{run.rebuilding ? m.problem_rebuilding() : m.problem_rebuild()}
			</Button>
		{:else if run && shown.action === 'update'}
			<Button size="sm" disabled={run.running} onclick={() => void run.getNewerData()}>
				{m.run_newer()}
			</Button>
		{:else if run && shown.action === 'settings'}
			<Button
				size="sm"
				variant="outline"
				href={settingLink(run.projectId, shown.settings?.id ?? 'name')}
				onclick={currentRun.leave}
			>
				{shown.settings?.label ?? m.problem_edit_config()}
			</Button>
		{:else if shown.action === 'operator'}
			<p class="text-muted-foreground text-xs">{m.problem_operator()}</p>
		{/if}

		<details class="text-muted-foreground text-xs">
			<summary class="cursor-pointer py-1 select-none">{m.problem_details()}</summary>
			<div class="space-y-1 pt-1">
				{#each details as line, index (index)}<p class="break-words">{line}</p>{/each}
				<CopyButton variant="ghost" text={() => details.join('\n')}>{m.problem_copy()}</CopyButton>
				<!-- By e-mail: the repository is private, so a link to it would be a dead end. -->
				<Button
					size="sm"
					variant="ghost"
					onclick={() => window.open(emailReportUrl(details), '_blank', 'noopener')}
				>
					{m.problem_report()}
				</Button>
			</div>
		</details>
	</div>
{:else}
	{#if unread || diagnostics.data}
		<p class="text-muted-foreground mb-2 ml-6.5 text-sm">{m.run_failure_incomplete()}</p>
	{/if}
{/each}

<ConfirmDialog
	bind:open={confirming}
	title={m.problem_rebuild_title()}
	description={m.problem_rebuild_text()}
	confirmLabel={m.problem_rebuild_confirm()}
	destructive
	onconfirm={() => void run?.rebuild()}
/>
