<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import AggregationEditor from '#lib/components/aggregation/AggregationEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>Aggregation — GHSCI</title>
</svelte:head>

<ConfigSection
	title="Aggregation"
	description="The analysis grid every map layer and grid-grain indicator is aggregated on. A project-level choice, independent of the population dataset — population and other gridded sources are allocated onto it."
	hint={m.hint_aggregation()}
>
	<AggregationEditor />
</ConfigSection>
