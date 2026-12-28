<script lang="ts">
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import SettingsPage from '#lib/components/settings/SettingsPage.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<SettingsPage page="pipeline">
	{#snippet children(schema)}
		<SettingsGroup
			{schema}
			title={m.settings_group_access()}
			settings={['min-open-space', 'sample-spacing']}
			more={['search-distance', 'intersection-radius']}
		/>
		<SettingsGroup
			{schema}
			title={m.settings_group_green()}
			settings={['greenness-threshold', 'image-year', 'green-images']}
			more={['cloud-cover']}
		/>
		<SettingsGroup
			{schema}
			title={m.settings_group_heat()}
			settings={['hot-season', 'heat-images']}
		/>
	{/snippet}
</SettingsPage>
