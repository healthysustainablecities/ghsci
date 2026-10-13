<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import OsmSourceEditor from '#lib/components/osm/OsmSourceEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<ConfigSection
	title={m.settings_section_osm()}
	description={m.osm_description()}
	hint={m.hint_osm()}
>
	<OsmSourceEditor />
</ConfigSection>
