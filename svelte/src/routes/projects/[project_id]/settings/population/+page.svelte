<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import PopulationSourceEditor from '#lib/components/population/PopulationSourceEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<ConfigSection
	title="Population"
	description="Where population counts come from."
	hint={m.hint_population()}
>
	<PopulationSourceEditor />
</ConfigSection>
