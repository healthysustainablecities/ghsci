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
	description="Your results are calculated and mapped on a grid of small square cells. Choose the type of grid and the cell size. Population is added up into these cells, whichever population source you use."
	hint={m.hint_aggregation()}
>
	<AggregationEditor />
</ConfigSection>
