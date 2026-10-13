<script lang="ts">
	import type { GtfsMetadata, GtfsSource } from '#lib/stores/project.svelte.js';
	import type { GtfsPreflightResponse } from '#lib/api/gtfs.js';
	import GtfsFeedCard from './GtfsFeedCard.svelte';
	import * as m from '#lib/paraglide/messages.js';

	let {
		feeds,
		preflights,
		pendingKeys,
		feedKey,
		onremove,
		onmeta
	}: {
		feeds: GtfsSource[];
		preflights: Record<string, GtfsPreflightResponse>;
		pendingKeys: Set<string>;
		feedKey: (feed: GtfsSource) => string;
		onremove: (index: number) => void;
		onmeta: (index: number, meta: Partial<GtfsMetadata>) => void;
	} = $props();
</script>

<div class="space-y-4">
	{#each feeds as feed, i (i)}
		{@const key = feedKey(feed)}
		<GtfsFeedCard
			{feed}
			index={i}
			preflight={preflights[key]}
			preflightPending={pendingKeys.has(key)}
			onremove={() => onremove(i)}
			onmeta={(meta) => onmeta(i, meta)}
		/>
	{/each}

	{#if feeds.length === 0}
		<p class="text-muted-foreground text-sm">{m.gtfs_no_feeds()}</p>
	{/if}
</div>
