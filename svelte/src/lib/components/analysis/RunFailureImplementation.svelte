<script lang="ts">
	// What happened when a run failed, and the ONE safe thing to do about it.
	//
	// Extracted verbatim from the Explore page so the Analysis workspace keeps it:
	// this was the single most damaging thing a naive merge of the three routes
	// would have deleted, because it lived on only one of them.
	//
	// One title, one explanation, one primary action. The raw exception is NEVER
	// rendered up front — it lives in the collapsed technical panel, because a
	// DuckDB stack message beside a Retry button told users nothing and invited an
	// action that could not work.
	import { RotateCw } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { ConfirmDialog } from '#lib/components/ui/confirm-dialog/index.js';
	import {
		failurePresentation,
		runDiagnosticsQuery,
		runScopedStep,
		technicalDetails,
		type FailedStep
	} from '#lib/api/diagnostics.js';
	import { roleFromNodeRef, stepLabel } from '#lib/components/layers/pipelineSteps.js';
	import { settingsHref } from '#lib/nav/paths.js';
	import { emailReportUrl } from '#lib/beta/report.js';

	let {
		projectId,
		runId,
		fallbackError = null,
		onRetry,
		onRebuild,
		rebuilding = false
	}: {
		projectId: string;
		/** The failed run to explain, or null when there is nothing to explain. */
		runId: string | null;
		/** Used when the run produced no per-step diagnostics. */
		fallbackError?: string | null;
		onRetry: () => void;
		/** Destructive: deletes built data + run history, then rebuilds. */
		onRebuild: () => void;
		rebuilding?: boolean;
	} = $props();

	// Not polled — a run with diagnostics is terminal.
	const diagnostics = runDiagnosticsQuery(() => runId);
	const rootIncident = $derived(diagnostics.data?.root_incident ?? null);
	const failedSteps = $derived.by(() => {
		const steps = diagnostics.data?.failed_steps ?? [];
		return steps.length === 0 && rootIncident ? [runScopedStep(rootIncident)] : steps;
	});
	const summaryFailure = $derived(fallbackError ?? 'The last run did not complete.');
	// When one shared cause took down every step (a worker crash, a storage fatal),
	// show it ONCE rather than repeating the same paragraph per step.
	const sharedCause = $derived(
		failedSteps.length > 0 && failedSteps.every((s) => s.from_run_root) ? failedSteps[0] : null
	);
	const shownSteps = $derived(sharedCause ? [sharedCause] : failedSteps);
	// The primary action is the most restrictive one any failed step demands: a
	// single invalidated step means the whole run's answer is "rebuild", never
	// "retry", regardless of what its siblings reported.
	const primary = $derived(
		failedSteps.find((s) => s.database_invalidated) ??
			failedSteps.find((s) => !failurePresentation(s).showRetry) ??
			failedSteps[0] ??
			null
	);
	const primaryPresentation = $derived(primary ? failurePresentation(primary) : null);
	const showRetry = $derived(primaryPresentation ? primaryPresentation.showRetry : true);
	const showRebuild = $derived(primaryPresentation?.showRebuild ?? false);
	let rebuildOpen = $state(false);
	let detailsOpen = $state(false);

	function stepName(step: FailedStep): string {
		return stepLabel(roleFromNodeRef(step.node_ref));
	}

	function isMissingGtfsDate(error: string | null | undefined): boolean {
		return !!error && /GTFS.+representative_date|representative service date/i.test(error);
	}

	// The one message-level special case worth keeping: a missing GTFS
	// representative date is common, self-inflicted and precisely fixable, and the
	// raw error does not say where to fix it.
	function friendlyFailure(error: string): string {
		if (isMissingGtfsDate(error)) {
			return 'Public transport is missing a representative service date. Choose a typical service day in Public transport settings, then run the analysis again.';
		}
		return error;
	}

	function stepMessage(step: FailedStep): string {
		return friendlyFailure(
			failurePresentation(step).message || step.technical_summary || 'This step failed.'
		);
	}

	const firstFailureError = $derived(
		primary ? primary.technical_summary || primary.user_message : summaryFailure
	);

	const settingsLink = $derived(
		primaryPresentation?.settings ??
			(isMissingGtfsDate(firstFailureError)
				? { section: 'gtfs', label: 'Edit public transport' }
				: { section: 'general', label: 'Edit configuration' })
	);
</script>

<div
	class="flex flex-col items-center gap-3 px-6 py-8 text-center"
	data-testid="run-failure"
	role="alert"
>
	<p class="text-destructive max-w-md text-sm font-medium">
		{primaryPresentation?.title ?? 'The analysis failed'}
	</p>
	{#if shownSteps.length > 0}
		<ul
			class="bg-muted/30 max-h-48 w-full max-w-md space-y-2 overflow-auto rounded-lg border p-3 text-left"
		>
			{#each shownSteps as f (f.task_id)}
				<li class="text-xs">
					{#if !sharedCause}
						<span class="text-destructive font-medium capitalize">{stepName(f)}</span>
					{/if}
					<span class="text-muted-foreground block break-words">{stepMessage(f)}</span>
				</li>
			{/each}
		</ul>
	{:else}
		<p class="text-muted-foreground max-w-md text-xs">{friendlyFailure(summaryFailure)}</p>
	{/if}

	<div class="flex items-center gap-3">
		{#if showRetry}
			<Button size="sm" onclick={onRetry} class="gap-1.5">
				<RotateCw class="size-3.5" /> Run again
			</Button>
		{/if}
		{#if showRebuild}
			<Button
				size="sm"
				variant="destructive"
				disabled={rebuilding}
				onclick={() => (rebuildOpen = true)}
				class="gap-1.5"
			>
				<RotateCw class="size-3.5" />
				{rebuilding ? 'Rebuilding…' : 'Rebuild project data'}
			</Button>
		{/if}
		{#if primaryPresentation?.action === 'settings' || !primaryPresentation}
			<a
				href={settingsHref(projectId, settingsLink.section)}
				class="text-muted-foreground text-xs underline"
			>
				{settingsLink.label}
			</a>
		{:else if primaryPresentation.action === 'operator'}
			<span class="text-muted-foreground text-xs">
				Contact your GHSCI operator with the details below.
			</span>
		{/if}
	</div>

	{#if primary}
		<!-- Disclosure, not the default view: an operator needs the incident id and
			 versions to act; a user needs neither to understand what happened. -->
		<details
			bind:open={detailsOpen}
			class="text-muted-foreground w-full max-w-md text-left text-xs"
		>
			<summary class="cursor-pointer select-none">Technical details</summary>
			<div class="bg-muted/30 mt-2 space-y-1 rounded-lg border p-3">
				{#each technicalDetails(primary, rootIncident) as line (line)}
					<p class="break-words">{line}</p>
				{/each}
				<Button
					size="sm"
					variant="ghost"
					class="mt-1 h-7 px-2"
					onclick={() =>
						navigator.clipboard?.writeText(technicalDetails(primary, rootIncident).join('\n'))}
				>
					Copy details
				</Button>
				<!-- Same lines, same redaction contract — one is copied, the other is
					 carried into a prefilled report so a tester reports in two clicks.
					 Routed to the no-account destination: the repository is private, so
					 sending a non-collaborator to GitHub from a failure screen is a 404
					 at the worst possible moment. -->
				<Button
					size="sm"
					variant="ghost"
					class="mt-1 h-7 px-2"
					onclick={() =>
						window.open(
							emailReportUrl(technicalDetails(primary, rootIncident)),
							'_blank',
							'noopener'
						)}
				>
					Report this failure
				</Button>
			</div>
		</details>
	{/if}
</div>

<ConfirmDialog
	bind:open={rebuildOpen}
	title="Rebuild project data?"
	description="Deletes this project's built data and its run history, then builds it again from your configuration. Your project, its configuration, saved snapshots and the incident record of this failure are all kept. This cannot be undone."
	confirmLabel="Rebuild"
	destructive
	onconfirm={onRebuild}
/>
