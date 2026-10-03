<script lang="ts">
	// Test-only stand-in for a page under the project layout. `seeded` is captured
	// ONCE at init — like Settings → Config's editor value and Settings → Region's
	// committed region — so it only changes if the layout remounts its children.
	import { projectStore } from '#lib/stores/project.svelte.js';

	const seeded = projectStore.config.name;
</script>

<span data-testid="project-body">{projectStore.id}</span>
<span data-testid="seeded-name">{seeded}</span>
