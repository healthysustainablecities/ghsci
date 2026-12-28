<script lang="ts">
	import type { Snippet } from 'svelte';
	import { configSchemaQuery } from '#lib/api/queries.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { isChanged } from '#lib/settings/draft.svelte.js';
	import { PAGES, settingIds, settingOf, type PageSlug } from '#lib/settings/registry.js';
	import type { JsonSchema } from '#lib/settings/schema.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import Setting from './Setting.svelte';

	// The frame of a Settings page: its name, its settings, and last those of its subject
	// that the project file changed and no page can.
	let { page, children }: { page: PageSlug; children: Snippet<[JsonSchema]> } = $props();

	const query = configSchemaQuery();
	const schema = $derived(query.data as JsonSchema | undefined);
	const fromFile = $derived(
		schema
			? settingIds.filter((id) => {
					const setting = settingOf(id);
					return (
						setting.page === page &&
						setting.control.kind === 'file' &&
						isChanged(id, projectStore.config, schema)
					);
				})
			: []
	);
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: PAGES[page]() })}</title>
</svelte:head>

<div class="max-w-2xl space-y-6">
	<h1 class="text-2xl font-semibold tracking-tight">{PAGES[page]()}</h1>
	<QueryState
		loading={!schema}
		loadingMessage={m.settings_loading()}
		failed={!schema && query.isError && m.config_schema_failed()}
		onretry={() => void query.refetch()}
	>
		{#if schema}
			{@render children(schema)}
			{#if fromFile.length}
				<Card class="space-y-6">
					{#each fromFile as id (id)}
						<Setting {id} {schema} />
					{/each}
				</Card>
			{/if}
		{/if}
	</QueryState>
</div>
