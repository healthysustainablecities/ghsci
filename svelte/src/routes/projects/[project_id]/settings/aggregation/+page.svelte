<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import AggregationEditor from '#lib/components/aggregation/AggregationEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.aggregation_page_title()}</title>
</svelte:head>

<ConfigSection
	title={m.settings_section_aggregation()}
	description={m.aggregation_description()}
	hint={m.hint_aggregation()}
>
	<AggregationEditor />
</ConfigSection>
