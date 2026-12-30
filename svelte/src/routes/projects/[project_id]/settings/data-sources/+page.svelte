<script lang="ts">
	import TimetableSettings from '#lib/components/gtfs/TimetableSettings.svelte';
	import StreetsSetting from '#lib/components/osm/StreetsSetting.svelte';
	import PopulationSetting from '#lib/components/population/PopulationSetting.svelte';
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import SettingsPage from '#lib/components/settings/SettingsPage.svelte';
</script>

<SettingsPage page="data-sources" wide>
	<div class="max-w-2xl space-y-6">
		<SettingsGroup><PopulationSetting /></SettingsGroup>
		<SettingsGroup><StreetsSetting /></SettingsGroup>
	</div>
	<TimetableSettings />
</SettingsPage>
