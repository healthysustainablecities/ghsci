<script lang="ts">
	// Test-only: the top bar's part in a page rendered alone, reading the project's data
	// again as the phases of a run end.
	import { refreshAfterPhases } from '#lib/api/afterPhase.svelte.js';
	import { projectWorkflowStateQuery } from '#lib/api/workflow.js';
	import { projectStore } from '#lib/stores/project.svelte.js';

	const projectId = () => projectStore.id || null;
	const workflow = projectWorkflowStateQuery(projectId);
	refreshAfterPhases(projectId, () => workflow.data);
</script>
