<script lang="ts">
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import OsmSourceEditor from '$lib/components/osm/OsmSourceEditor.svelte';
</script>

<ConfigSection
	title="OSM Data"
	description="OpenStreetMap is required — by region download or file upload — and powers the network, POI, open-space, and accessibility indicators."
>
	<OsmSourceEditor />
</ConfigSection>
