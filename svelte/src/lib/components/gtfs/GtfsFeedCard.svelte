<script lang="ts">
	import { Trash2 } from '@lucide/svelte';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { GtfsMetadata, GtfsSource } from '#lib/stores/project.svelte.js';
	import type { GtfsPreflightResponse } from '#lib/api/gtfs.js';
	import GtfsPreflightStatus from './GtfsPreflightStatus.svelte';
	import * as m from '#lib/paraglide/messages.js';

	let {
		feed,
		index,
		preflight = null,
		preflightPending = false,
		onremove,
		onmeta
	}: {
		feed: GtfsSource;
		index: number;
		preflight?: GtfsPreflightResponse | null;
		preflightPending?: boolean;
		onremove: () => void;
		onmeta: (meta: Partial<GtfsMetadata>) => void;
	} = $props();
</script>

<div class="bg-card text-card-foreground space-y-3 rounded-md border p-3">
	<div class="flex items-start justify-between gap-3">
		<div class="min-w-0 flex-1 space-y-2">
			<div class="flex flex-wrap items-baseline gap-x-2 gap-y-1">
				<p class="truncate text-sm font-semibold">
					{feed.metadata.title || m.gtfs_feed_fallback({ number: String(index + 1) })}
				</p>
				{#if feed.params.fetch}
					<p class="text-muted-foreground truncate text-xs">
						{m.gtfs_fetched({ provider: feed.params.fetch.provider })}
					</p>
				{:else if feed.metadata.short_name}
					<p class="text-muted-foreground truncate font-mono text-xs">{feed.metadata.short_name}</p>
				{:else}
					<p class="text-muted-foreground text-xs">{m.gtfs_uploaded_file()}</p>
				{/if}
			</div>
			<GtfsPreflightStatus result={preflight} pending={preflightPending} />
		</div>
		<Button variant="ghost" size="icon-sm" onclick={onremove} aria-label={m.gtfs_remove()}>
			<Trash2 class="size-4" />
		</Button>
	</div>

	<dl class="grid gap-x-4 gap-y-2 text-xs sm:grid-cols-2">
		<div class="min-w-0">
			<dt class="text-muted-foreground">{m.gtfs_operator()}</dt>
			<dd class="break-words font-medium">{feed.metadata.attribution || m.gtfs_unknown()}</dd>
		</div>
		<div class="min-w-0">
			<dt class="text-muted-foreground">{m.gtfs_license()}</dt>
			<dd class="break-words font-medium">{feed.metadata.license || m.gtfs_unknown()}</dd>
		</div>
		<div class="min-w-0 sm:col-span-2">
			<dt class="text-muted-foreground">{m.gtfs_citation_label()}</dt>
			<dd class="break-words font-medium">{feed.metadata.citations[0] ?? m.gtfs_unknown()}</dd>
		</div>
	</dl>

	<details class="rounded-md border bg-muted/20 px-3 py-2">
		<summary class="cursor-pointer text-xs font-medium text-muted-foreground">
			{m.gtfs_edit_metadata()}
		</summary>
		<div class="mt-3 grid gap-3 sm:grid-cols-2">
			<div class="space-y-1.5">
				<Label for={`gtfs-title-${index}`}>{m.gtfs_feed_name()}</Label>
				<Input
					id={`gtfs-title-${index}`}
					value={feed.metadata.title}
					oninput={(e) => onmeta({ title: e.currentTarget.value })}
					placeholder={m.gtfs_feed_name_placeholder()}
				/>
			</div>
			<div class="space-y-1.5">
				<Label for={`gtfs-attr-${index}`}>{m.gtfs_attribution()}</Label>
				<Input
					id={`gtfs-attr-${index}`}
					value={feed.metadata.attribution}
					oninput={(e) => onmeta({ attribution: e.currentTarget.value })}
					placeholder={m.gtfs_attribution_placeholder()}
				/>
			</div>
			<div class="space-y-1.5">
				<Label for={`gtfs-lic-${index}`}>{m.gtfs_license()}</Label>
				<Input
					id={`gtfs-lic-${index}`}
					value={feed.metadata.license}
					oninput={(e) => onmeta({ license: e.currentTarget.value })}
					placeholder={m.gtfs_license_placeholder()}
				/>
			</div>
			<div class="space-y-1.5">
				<Label for={`gtfs-cite-${index}`}>{m.gtfs_citation()}</Label>
				<Input
					id={`gtfs-cite-${index}`}
					value={feed.metadata.citations[0] ?? ''}
					oninput={(e) =>
						onmeta({ citations: e.currentTarget.value ? [e.currentTarget.value] : [] })}
					placeholder={m.gtfs_citation_placeholder()}
				/>
			</div>
		</div>
	</details>
</div>
