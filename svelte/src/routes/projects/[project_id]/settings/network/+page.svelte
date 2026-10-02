<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import StreetNetworkEditor from '#lib/components/network/StreetNetworkEditor.svelte';
</script>

<svelte:head>
	<title>Street Network — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Street Network"
	description="How the routable street network is built from OpenStreetMap — the travel-mode profile and topology tuning that the network, sample-point and accessibility indicators are computed on."
>
	<StreetNetworkEditor />
</ConfigSection>
