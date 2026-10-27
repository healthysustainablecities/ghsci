<script lang="ts">
	import { PREFERENCE_GROUPS } from '#lib/components/preferences/registry.js';
	import * as m from '#lib/paraglide/messages.js';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
	const group = $derived(PREFERENCE_GROUPS.find((candidate) => candidate.id === data.id)!);
</script>

<svelte:head><title>{m.preferences_page_title({ section: group.label })}</title></svelte:head>

{#await group.load() then { default: Section }}
	<Section />
{/await}
