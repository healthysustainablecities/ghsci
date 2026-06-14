<script lang="ts">
	// App-level preferences — display settings that apply across ALL projects (not
	// project config). Currently the map visualization knobs. Reachable from the
	// dashboard and the Explore header; uses the root layout (no project-settings
	// sidebar) because it is not project-scoped.
	import { ArrowLeft, Map } from '@lucide/svelte';
	import { projectStore } from '$lib/stores/project.svelte';
	import { Button } from '$lib/components/ui/button';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import MapPreferences from '$lib/components/preferences/MapPreferences.svelte';
</script>

<svelte:head><title>GHSCI — Preferences</title></svelte:head>

<div class="mx-auto max-w-3xl px-6 py-10">
	<!-- Header: Dashboard on the left; a direct "Back to map" on the right when a
		project is open, so you can iterate map → tweak prefs → back to the map and
		see the changes (they persist + the map reads them reactively). -->
	<div class="mb-6 flex items-center justify-between gap-4">
		<a
			href="/"
			class="text-muted-foreground hover:text-foreground inline-flex items-center gap-1.5 text-sm"
		>
			<ArrowLeft class="size-4" /> Dashboard
		</a>
		{#if projectStore.id}
			<Button href="/explore" variant="outline" size="sm" class="gap-2">
				<Map class="size-4" /> Back to map
			</Button>
		{/if}
	</div>

	<ConfigSection
		title="Map appearance"
		description="How pipeline layers are drawn on the Explore map. These settings are saved in this browser and apply to every project."
	>
		<MapPreferences />
	</ConfigSection>
</div>
