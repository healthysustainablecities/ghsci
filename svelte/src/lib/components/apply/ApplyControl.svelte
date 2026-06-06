<script lang="ts">
	// Runs the pipeline for a project: POST /apply → poll the run → show progress
	// → refresh the Explore map (layer manifest + region) when it finishes. This
	// is the missing "apply" step between authoring a config and seeing layers.
	import { browser } from '$app/environment';
	import { createQuery, useQueryClient } from '@tanstack/svelte-query';
	import { api } from '$lib/api/client';
	import { problemMessage } from '$lib/api/submit';
	import { Button } from '$lib/components/ui/button';
	import type { ProjectConfig } from '$lib/stores/project.svelte';

	let {
		projectId,
		config,
		onapplied
	}: { projectId: string; config: ProjectConfig; onapplied?: () => void } = $props();

	const TERMINAL = new Set(['succeeded', 'partial_success', 'failed', 'cancelled']);

	// Humanize a task node_ref into a short step name. Loader steps are
	// "{provider}.{role}.{keys}" → show the role (e.g. "network", "sample points");
	// indicators are a bare slug → show it.
	function stepLabel(nodeRef: string): string {
		const role = nodeRef.includes('.') ? nodeRef.split('.')[1] : nodeRef;
		return (role ?? nodeRef).replace(/_/g, ' ');
	}

	let runId = $state<string | null>(null);
	let posting = $state(false);
	let errorMsg = $state<string | null>(null);
	const qc = useQueryClient();

	// Poll the run while it's non-terminal.
	const run = createQuery(() => ({
		queryKey: ['run', runId],
		enabled: browser && !!runId,
		refetchInterval: (query) => {
			const status = (query.state.data as { status?: string } | undefined)?.status;
			return status && TERMINAL.has(status) ? false : 1500;
		},
		queryFn: async () => {
			const { data, error } = await api.GET('/api/v1/runs/{run_id}', {
				params: { path: { run_id: runId as string } }
			});
			if (error || !data) throw new Error(problemMessage(error));
			// While running, peek at the task list to name the current step.
			let currentStep: string | null = null;
			if (!TERMINAL.has(data.status)) {
				const tasks = await api.GET('/api/v1/runs/{run_id}/tasks', {
					params: { path: { run_id: runId as string } }
				});
				const items = (tasks.data?.items ?? []) as Array<{
					node_ref: string;
					status: string;
				}>;
				const active = items.find((t) => t.status === 'running');
				if (active) currentStep = stepLabel(active.node_ref);
			}
			return { ...data, currentStep };
		}
	}));

	// When the run reaches a terminal state, refresh the map with whatever it
	// produced (even a partial_success writes region/grid before a later failure).
	let notifiedRun: string | null = null;
	$effect(() => {
		const status = run.data?.status;
		if (status && TERMINAL.has(status) && notifiedRun !== runId) {
			notifiedRun = runId;
			qc.invalidateQueries({ queryKey: ['layers', projectId] });
			qc.invalidateQueries({ queryKey: ['region-bbox', projectId] });
			onapplied?.();
		}
	});

	async function apply() {
		errorMsg = null;
		notifiedRun = null;
		runId = null;
		posting = true;
		try {
			const { data, error } = await api.POST('/api/v1/projects/{project_id}/apply', {
				params: { path: { project_id: projectId } },
				body: config as never
			});
			if (error || !data) {
				errorMsg = problemMessage(error);
				return;
			}
			runId = (data as { run_id: string }).run_id;
		} finally {
			posting = false;
		}
	}

	const status = $derived(run.data?.status ?? null);
	const counts = $derived(run.data?.task_counts ?? null);
	const running = $derived(posting || (!!runId && (!status || !TERMINAL.has(status))));
	const done = $derived(
		counts ? counts.succeeded + counts.failed + counts.skipped + counts.cancelled : 0
	);
	const currentStep = $derived(
		(run.data as { currentStep?: string | null } | undefined)?.currentStep ?? null
	);

	const LABEL: Record<string, string> = {
		pending: 'Queued…',
		running: 'Running…',
		succeeded: 'Applied ✓',
		partial_success: 'Applied (partial) ⚠',
		failed: 'Apply failed',
		cancelled: 'Cancelled'
	};
</script>

<div class="flex flex-wrap items-center gap-3">
	<Button onclick={apply} disabled={running} class="gap-2">
		{#if running}
			<span class="h-4 w-4 animate-spin rounded-full border-2 border-current border-t-transparent"
			></span>
			Applying…
		{:else}
			Apply
		{/if}
	</Button>

	{#if status}
		<span
			class="text-xs {status === 'failed'
				? 'text-destructive'
				: status === 'partial_success'
					? 'text-amber-600'
					: 'text-muted-foreground'}"
		>
			{#if running && currentStep}{currentStep}…{:else}{LABEL[status] ??
					status}{/if}{#if counts && counts.total > 0}
				· {done}/{counts.total} tasks{/if}
		</span>
	{/if}

	{#if errorMsg}
		<span class="text-destructive text-xs">{errorMsg}</span>
	{/if}
</div>
