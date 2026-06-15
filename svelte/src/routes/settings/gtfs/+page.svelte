<script lang="ts">
	import ConfigSection from '$lib/components/config/ConfigSection.svelte';
	import GtfsSourceEditor from '$lib/components/gtfs/GtfsSourceEditor.svelte';
</script>

<ConfigSection
	title="Public transport"
	description="Optional. Upload one or more GTFS .zip feeds to add transit stops and enable the public-transport access indicators. Each feed needs provenance (name, operator, license, source) and a shared representative service day."
>
	<GtfsSourceEditor />
</ConfigSection>
