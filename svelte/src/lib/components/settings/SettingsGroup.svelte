<script lang="ts">
	import { Card } from '#lib/components/ui/card/index.js';
	import { Disclosure } from '#lib/components/ui/disclosure/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { isChanged, problems } from '#lib/settings/draft.svelte.js';
	import type { SettingId } from '#lib/settings/registry.js';
	import type { JsonSchema } from '#lib/settings/schema.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import Setting from './Setting.svelte';

	// Settings under one title, the less needed ones folded.
	let {
		title,
		settings,
		more = [],
		schema
	}: {
		title: string;
		settings: readonly SettingId[];
		more?: readonly SettingId[];
		schema: JsonSchema;
	} = $props();

	const uid = $props.id();
	const changed = $derived(more.filter((id) => isChanged(id, projectStore.config, schema)).length);
	// Open on something to correct; from then on the reader's.
	// svelte-ignore state_referenced_locally
	let open = $state(more.some((id) => problems.has(id)));
</script>

<Card class="space-y-6" aria-labelledby={uid}>
	<h2 id={uid} class="text-base font-semibold">{title}</h2>
	{#each settings as id (id)}
		<Setting {id} {schema} />
	{/each}
	{#if more.length}
		<Disclosure
			bind:open
			title={changed ? m.settings_more_changed({ count: changed }) : m.settings_more()}
		>
			<div class="space-y-6">
				{#each more as id (id)}
					<Setting {id} {schema} />
				{/each}
			</div>
		</Disclosure>
	{/if}
</Card>
