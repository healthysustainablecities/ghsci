<script lang="ts">
	// Compatibility redirect: flat /settings/<slug> → /projects/<id>/settings/<slug>,
	// preserving the section the link pointed at.
	import { page } from '$app/state';
	import { goto } from '$app/navigation';
	import { projectPath } from '$lib/nav/paths';
	import { readPointer } from '$lib/stores/project/persistence';
	import { projectStore } from '$lib/stores/project.svelte';

	$effect(() => {
		const id = projectStore.id || readPointer();
		const rest = page.params.rest || 'general';
		goto(id ? projectPath(id, `settings/${rest}`) : '/', { replaceState: true });
	});
</script>
