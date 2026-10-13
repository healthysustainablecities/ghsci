<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import ConfigForm from '#lib/components/config/ConfigForm.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.open_space_page_title()}</title>
</svelte:head>

<ConfigSection title={m.settings_section_open_space()} description={m.open_space_description()}>
	<ConfigForm section="open_space" />
</ConfigSection>
