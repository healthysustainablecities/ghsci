<script lang="ts">
	// Compatibility redirect: flat /data → the project-scoped Data section.
	import { goto } from '$app/navigation';
	import { projectPath } from '$lib/nav/paths';
	import { readPointer } from '$lib/stores/project/persistence';
	import { projectStore } from '$lib/stores/project.svelte';

	$effect(() => {
		const id = projectStore.id || readPointer();
		goto(id ? projectPath(id, 'data') : '/', { replaceState: true });
	});
</script>
