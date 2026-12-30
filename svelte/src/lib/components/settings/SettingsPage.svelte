<script lang="ts">
	import type { Snippet } from 'svelte';
	import { page as address } from '$app/state';
	import { configSchemaQuery } from '#lib/api/queries.js';
	import { QueryState } from '#lib/components/ui/query-state/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { setSettingsSchema } from '#lib/settings/context.js';
	import { isChanged } from '#lib/settings/draft.svelte.js';
	import { PAGES, settingIds, settingOf, type PageSlug } from '#lib/settings/registry.js';
	import type { JsonSchema } from '#lib/settings/schema.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import SectionPage from './SectionPage.svelte';
	import SettingsGroup from './SettingsGroup.svelte';

	// The frame of a Settings page: its name, its settings, and last those of its subject
	// that the project file changed and no page can.
	let {
		page,
		wide,
		children
	}: {
		page: PageSlug;
		/** Room for a list or a map. The page's plain fields then keep `max-w-2xl` themselves. */
		wide?: boolean;
		children: Snippet;
	} = $props();

	const query = configSchemaQuery();
	const schema = $derived(query.data as JsonSchema | undefined);
	setSettingsSchema(() => schema!);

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

	/** Leads to the setting the address names. */
	function reveal(node: HTMLElement): void {
		const id = address.url.hash.slice(1);
		if (!id) return;
		requestAnimationFrame(() => {
			node.querySelector(`#${CSS.escape(id)}-label`)?.scrollIntoView({ block: 'center' });
			document.getElementById(id)?.focus({ preventScroll: true });
		});
	}
</script>

<svelte:head>
	<title>{m.settings_page_title({ section: PAGES[page]() })}</title>
</svelte:head>

<SectionPage title={PAGES[page]()} {wide}>
	<QueryState
		loading={!schema}
		loadingMessage={m.settings_loading()}
		failed={!schema && query.isError && m.config_schema_failed()}
		onretry={() => void query.refetch()}
	>
		<div class="space-y-6" {@attach reveal}>
			{@render children()}
			{#if fromFile.length}
				<div class="max-w-2xl"><SettingsGroup settings={fromFile} /></div>
			{/if}
		</div>
	</QueryState>
</SectionPage>
