<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import PopulationSourceEditor from '#lib/components/population/PopulationSourceEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.settings_section_population() })}</title>
</svelte:head>

<ConfigSection
	title={m.settings_section_population()}
	description={m.population_description()}
	hint={m.hint_population()}
>
	<PopulationSourceEditor />
</ConfigSection>
