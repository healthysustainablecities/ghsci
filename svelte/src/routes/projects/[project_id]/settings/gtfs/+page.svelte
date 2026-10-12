<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import GtfsSourceEditor from '#lib/components/gtfs/GtfsSourceEditor.svelte';
</script>

<ConfigSection
	title="Public transport"
	description="Optional. Add GTFS feeds to measure access to public transport."
>
	<GtfsSourceEditor />
</ConfigSection>
