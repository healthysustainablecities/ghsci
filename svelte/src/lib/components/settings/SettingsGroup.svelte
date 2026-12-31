<script lang="ts">
	import type { Snippet } from 'svelte';
	import { page } from '$app/state';
	import { Card } from '#lib/components/ui/card/index.js';
	import { Disclosure } from '#lib/components/ui/disclosure/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { settingsSchema } from '#lib/settings/context.js';
	import { isChanged, problems } from '#lib/settings/draft.svelte.js';
	import type { SettingId } from '#lib/settings/registry.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import Setting from './Setting.svelte';

	// Settings that belong together: those the registry draws by name, those the page draws
	// itself (`children`), and the less needed ones folded.
	let {
		title,
		settings = [],
		more = [],
		children,
		moreChildren,
		openMore = false
	}: {
		title?: string;
		settings?: readonly SettingId[];
		more?: readonly SettingId[];
		children?: Snippet;
		/** The folded ones, when the page draws them. */
		moreChildren?: Snippet;
		/** The page has something to show among the folded ones. */
		openMore?: boolean;
	} = $props();

	const uid = $props.id();
	const schema = settingsSchema();
	const changed = $derived(
		more.filter((id) => isChanged(id, projectStore.config, schema())).length
	);
	// Open on something to correct, or on the one a link leads to; then the reader's.
	const asked = () => openMore || more.some((id) => problems.has(id) || page.url.hash === `#${id}`);
	let open = $state(asked());
	$effect(() => {
		if (asked()) open = true;
	});
</script>

<Card class="space-y-6" aria-labelledby={title ? uid : undefined}>
	{#if title}<h2 id={uid} class="text-base font-semibold">{title}</h2>{/if}
	{#each settings as id (id)}
		<Setting {id} />
	{/each}
	{@render children?.()}
	{#if more.length}
		<Disclosure
			bind:open
			title={changed ? m.settings_more_changed({ count: changed }) : m.settings_more()}
		>
			<div class="space-y-6">
				{#if moreChildren}
					{@render moreChildren()}
				{:else}
					{#each more as id (id)}
						<Setting {id} />
					{/each}
				{/if}
			</div>
		</Disclosure>
	{/if}
</Card>
