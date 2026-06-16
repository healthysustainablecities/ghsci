<script lang="ts">
	// App-level preferences — display settings that apply across ALL projects (not
	// project config). Currently the map visualization knobs. Reachable from the app
	// top bar (the Preferences gear); uses the root layout (no project-settings
	// sidebar) because it is not project-scoped.
	import { topbar } from '$lib/stores/topbar.svelte';
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import MapPreferences from '$lib/components/preferences/MapPreferences.svelte';

	// No top-bar action on this page — clear any left by the previous route.
	$effect(() => {
		topbar.clear();
	});
</script>

<svelte:head><title>GHSCI — Preferences</title></svelte:head>

<div class="mx-auto max-w-3xl px-6 py-10">
	<ConfigSection
		title="Map appearance"
		description="How pipeline layers are drawn on the Explore map. These settings are saved in this browser and apply to every project."
	>
		<MapPreferences />
	</ConfigSection>
</div>
