<script lang="ts">
	// Compatibility redirect from the pre-project-scoped, pre-merge URLs.
	//
	// Explore, Indicators and Results were three destinations for ONE workflow;
	// they are one Analysis workspace now, and routes carry the project id so a
	// link means one thing regardless of what the store happens to hold. The
	// pointer resolves which project an unscoped link meant. Delete after one
	// release.
	import { goto } from '$app/navigation';
	import { projectPath } from '$lib/nav/paths';
	import { readPointer } from '$lib/stores/project/persistence';
	import { projectStore } from '$lib/stores/project.svelte';

	$effect(() => {
		const id = projectStore.id || readPointer();
		goto(id ? projectPath(id, 'analysis') : '/', { replaceState: true });
	});
</script>
