<script lang="ts">
	import ConfigSection from '#lib/components/config/ConfigSection.svelte';
	import StreetNetworkEditor from '#lib/components/network/StreetNetworkEditor.svelte';
	import * as m from '#lib/paraglide/messages.js';
</script>

<svelte:head>
	<title>{m.network_page_title()}</title>
</svelte:head>

<ConfigSection title={m.settings_section_network()} description={m.network_description()}>
	<StreetNetworkEditor />
</ConfigSection>
