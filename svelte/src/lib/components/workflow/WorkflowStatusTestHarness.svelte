<script lang="ts">
	import WorkflowInspector from './WorkflowInspector.svelte';
	import WorkflowStatusBar from './WorkflowStatusBar.svelte';
	import type { WorkflowBarAction, WorkflowPhaseView } from './model';

	let {
		phases,
		onPhaseAction,
		action = null,
		onAction
	}: {
		phases: ReadonlyArray<WorkflowPhaseView>;
		onPhaseAction?: (phaseKey: string) => void | Promise<void>;
		action?: WorkflowBarAction | null;
		onAction?: () => void | Promise<void>;
	} = $props();
	let open = $state(false);
</script>

<div class="flex h-96 flex-col">
	<WorkflowStatusBar
		title="Project workflow"
		{phases}
		{action}
		{onAction}
		{onPhaseAction}
		detailsOpen={open}
		onDetailsToggle={() => (open = !open)}
	/>
	<div class="relative flex min-h-0 flex-1">
		<div class="min-w-0 flex-1"></div>
		<WorkflowInspector
			{open}
			title="Project workflow"
			summary="Compute indicators"
			{phases}
			onClose={() => (open = false)}
			{onPhaseAction}
		/>
	</div>
</div>
