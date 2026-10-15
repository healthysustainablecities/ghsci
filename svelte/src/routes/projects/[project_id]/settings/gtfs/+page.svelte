<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import GtfsSourceEditor from '#lib/components/gtfs/GtfsSourceEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: m.settings_section_gtfs() })}</title>
</svelte:head>

<ConfigSection title={m.settings_section_gtfs()} description={m.gtfs_description()}>
	<GtfsSourceEditor />
</ConfigSection>
