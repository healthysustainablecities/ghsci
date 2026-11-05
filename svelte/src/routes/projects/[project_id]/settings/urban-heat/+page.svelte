<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import ConfigForm from '#lib/components/config/ConfigForm.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.urban_heat_page_title()}</title>
</svelte:head>

<ConfigSection title={m.settings_section_urban_heat()} description={m.urban_heat_description()}>
	<ConfigForm section="urban_heat" />
</ConfigSection>
