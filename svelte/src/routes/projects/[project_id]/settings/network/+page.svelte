<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import StreetNetworkEditor from '#lib/components/network/StreetNetworkEditor.svelte';
</script>

<svelte:head>
	<title>Street Network — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Street Network"
	description="How the street network is built from OpenStreetMap."
>
	<StreetNetworkEditor />
</ConfigSection>
