<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import PopulationSourceEditor from '#lib/components/population/PopulationSourceEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<ConfigSection
	title="Population"
	description="The population grid (a GeoTIFF raster) drives the density and population-access indicators. Upload a raster covering your region — a GHS-POP crop is the typical source."
	hint={m.hint_population()}
>
	<PopulationSourceEditor />
</ConfigSection>
