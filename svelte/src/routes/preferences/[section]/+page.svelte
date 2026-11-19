<script lang="ts">
	import { PREFERENCE_GROUPS } from '#lib/components/preferences/registry.js';
	import * as m from '#lib/paraglide/messages.js';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
	const group = $derived(PREFERENCE_GROUPS.find((candidate) => candidate.id === data.id)!);
</script>

<svelte:head><title>{m.preferences_page_title({ section: group.label })}</title></svelte:head>

{#await group.load()}
	<!-- Every section's own ConfigSection already renders a visible <h1>{group.label}</h1>;
		this sr-only one only covers the gap before that chunk has loaded, so the page is
		never briefly headingless, and never has two level-one headings once it has. -->
	<h1 class="sr-only">{group.label}</h1>
{:then { default: Section }}
	<Section />
{/await}
