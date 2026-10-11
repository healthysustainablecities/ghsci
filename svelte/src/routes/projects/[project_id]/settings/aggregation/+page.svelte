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
	description="The grid of square cells your results are calculated and mapped on."
	hint={m.hint_aggregation()}
>
	<AggregationEditor />
</ConfigSection>
