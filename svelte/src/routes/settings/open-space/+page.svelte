<script lang="ts">
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import OpenSpaceEditor from '$lib/components/open-space/OpenSpaceEditor.svelte';
</script>

<svelte:head>
	<title>Open space — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Open space"
	description="Public open spaces (parks, plazas, sports grounds, …) detected from OpenStreetMap and used as accessibility destinations. Optionally filter out spaces below a minimum public area."
>
	<OpenSpaceEditor />
</ConfigSection>
