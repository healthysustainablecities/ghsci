<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import OsmSourceEditor from '#lib/components/osm/OsmSourceEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<ConfigSection
	title="OSM Data"
	description="Required. Streets, destinations and open space come from OpenStreetMap."
	hint={m.hint_osm()}
>
	<OsmSourceEditor />
</ConfigSection>
