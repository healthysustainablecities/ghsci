<script lang="ts">
	import ShownIndicators from '#lib/components/indicators/ShownIndicators.svelte';
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import SettingsPage from '#lib/components/settings/SettingsPage.svelte';
</script>

<SettingsPage page="indicators">
	<SettingsGroup><ShownIndicators /></SettingsGroup>
</SettingsPage>
