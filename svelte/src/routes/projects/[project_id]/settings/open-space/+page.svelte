<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import ConfigForm from '#lib/components/config/ConfigForm.svelte';
</script>

<svelte:head>
	<title>Open space — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Open space"
	description="Parks, squares and other public open spaces from OpenStreetMap."
>
	<ConfigForm section="open_space" />
</ConfigSection>
