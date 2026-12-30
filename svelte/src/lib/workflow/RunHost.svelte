<script lang="ts">
	// The one owner of a project's run: it starts, cancels and follows it for every page of
	// the project and those outside it. It draws nothing. The root layout mounts one for the open
	// project.
	import { untrack } from 'svelte';
	import { currentRun } from './currentRun.svelte.js';
	import { createProjectRun } from './projectRun.svelte.js';

	let { projectId }: { projectId: string } = $props();

	// Read once: what this run starts late (after a rebuild) is still for its own project.
	const run = createProjectRun(untrack(() => projectId));
	$effect(() => currentRun.enter(run));
</script>
