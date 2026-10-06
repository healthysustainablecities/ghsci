<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import PopulationSourceEditor from '#lib/components/population/PopulationSourceEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<ConfigSection
	title="Population"
	description="The population source drives the density and population-access indicators. By default it is downloaded for your region (GHS-POP at its native 100 m); WorldPop, or a GeoTIFF of your own, are the alternatives."
	hint={m.hint_population()}
>
	<PopulationSourceEditor />
</ConfigSection>
