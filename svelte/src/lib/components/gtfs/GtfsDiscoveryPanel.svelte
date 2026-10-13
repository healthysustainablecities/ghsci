<script lang="ts">
	import { Plus, Search } from '@lucide/svelte';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import { SelectField } from '#lib/components/ui/select/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { GtfsProvider, GtfsVerifiedCandidate } from '#lib/api/gtfs.js';
	import { around } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		provider,
		candidates,
		rejectedCount = 0,
		rejectionReasons = {},
		addedFeedIds,
		pendingCandidateIds,
		hasServiceDate,
		regionPreviewable,
		hasBbox,
		regionPending,
		queryPending,
		queryElapsed = 0,
		queryError = null,
		regionHref,
		hasSearched = false,
		addError = null,
		onproviderchange,
		onsearch,
		oncancel,
		onadd
	}: {
		provider: GtfsProvider;
		candidates: GtfsVerifiedCandidate[];
		rejectedCount?: number;
		rejectionReasons?: Record<string, number>;
		addedFeedIds: Set<string>;
		pendingCandidateIds: Set<string>;
		hasServiceDate: boolean;
		regionPreviewable: boolean;
		hasBbox: boolean;
		regionPending: boolean;
		queryPending: boolean;
		queryElapsed?: number;
		queryError?: string | null;
		regionHref: string;
		hasSearched?: boolean;
		addError?: string | null;
		onproviderchange: (provider: GtfsProvider) => void;
		onsearch: () => void | Promise<void>;
		oncancel: () => void;
		onadd: (candidate: GtfsVerifiedCandidate) => void | Promise<void>;
	} = $props();

	const canSearch = $derived(hasServiceDate && hasBbox && !queryPending);

	const PROVIDERS = [
		{ value: 'mobilitydatabase', label: m.gtfs_provider_mobilitydatabase() },
		{ value: 'transitland', label: m.gtfs_provider_transitland() }
	] as const satisfies readonly { value: GtfsProvider; label: string }[];

	const [firstBefore, firstAfter] = around((region) => m.gtfs_region_first({ region }));
	const [unreadBefore, unreadAfter] = around((region) => m.gtfs_region_unreadable({ region }));
</script>

<SelectField
	label={m.gtfs_provider()}
	value={provider}
	options={PROVIDERS}
	onvalue={onproviderchange}
/>

<div class="space-y-3">
	{#if !regionPreviewable}
		<p class="text-muted-foreground text-sm">
			{firstBefore}<a href={regionHref} class="underline">{m.settings_section_region()}</a
			>{firstAfter}
		</p>
	{:else if !hasBbox && regionPending}
		<p class="text-muted-foreground flex items-center gap-2 text-sm">
			<Spinner class="size-3.5" aria-hidden="true" />
			{m.gtfs_resolving_region()}
		</p>
	{:else if !hasBbox}
		<p class="text-muted-foreground text-sm">
			{unreadBefore}<a href={regionHref} class="underline">{m.settings_section_region()}</a
			>{unreadAfter}
		</p>
	{:else}
		<div class="flex flex-wrap items-center gap-3">
			<Button
				type="button"
				variant="default"
				class="gap-2"
				disabled={!canSearch}
				onclick={onsearch}
				title={!hasServiceDate
					? m.gtfs_search_needs_date()
					: !hasBbox
						? m.gtfs_search_needs_region()
						: undefined}
			>
				{#if queryPending}
					<Spinner class="size-4" aria-hidden="true" />
					<!-- The elapsed count is the point: the server downloads and preflights
						 every candidate in one request, so this legitimately runs for tens of
						 seconds, and a still spinner over that long reads as hung. -->
					{m.gtfs_verifying({ seconds: String(queryElapsed) })}
				{:else}
					<Search class="size-4" />
					{m.gtfs_find()}
				{/if}
			</Button>
			{#if queryPending}
				<Button type="button" variant="outline" onclick={oncancel}>{m.gtfs_cancel()}</Button>
			{/if}
			<p class="text-muted-foreground text-xs">
				{#if queryPending}
					{m.gtfs_verifying_hint()}
				{:else}
					{m.gtfs_find_hint()}
				{/if}
			</p>
		</div>
	{/if}

	{#if queryError}
		<p class="text-destructive text-sm" role="alert">
			{queryError}
		</p>
	{:else if hasSearched && candidates.length === 0}
		<p class="text-muted-foreground text-sm">
			{m.gtfs_none_found()}
		</p>
	{/if}

	{#if candidates.length > 0}
		<ul class="divide-y rounded-md border">
			{#each candidates as c (c.id)}
				{@const pending = pendingCandidateIds.has(c.id)}
				<li class="flex flex-col gap-3 px-4 py-3 sm:flex-row sm:items-center">
					<div class="min-w-0 flex-1 space-y-1">
						<div class="flex flex-wrap items-center gap-x-2 gap-y-1">
							<p class="min-w-0 truncate text-sm font-medium">{c.name}</p>
							{#if c.match_quality === 'weak_metadata'}
								<span class="rounded border px-1.5 py-0.5 text-xs text-muted-foreground">
									{m.gtfs_metadata_mismatch()}
								</span>
							{/if}
						</div>
						<p class="text-muted-foreground break-words text-xs">
							{[c.operator, c.location, c.license].filter(Boolean).join(' · ')}
						</p>
						<p class="text-muted-foreground text-xs">
							{m.gtfs_candidate_summary({
								stops: String(c.preflight.summary.served_stop_count_in_aoi),
								trips: String(c.preflight.summary.in_window_trip_count_in_aoi)
							})}
						</p>
					</div>
					<Button
						variant="outline"
						size="sm"
						class="gap-1"
						disabled={addedFeedIds.has(c.id) || pending || !hasServiceDate}
						title={!hasServiceDate ? m.gtfs_add_needs_date() : undefined}
						onclick={() => onadd(c)}
					>
						{#if pending}
							<Spinner class="size-3.5" aria-hidden="true" />
						{:else}
							<Plus class="size-4" />
						{/if}
						{pending ? m.gtfs_adding() : addedFeedIds.has(c.id) ? m.gtfs_added() : m.gtfs_add()}
					</Button>
				</li>
			{/each}
		</ul>
	{/if}
	{#if rejectedCount > 0}
		<details class="rounded-md border bg-muted/20 px-3 py-2 text-xs">
			<summary class="cursor-pointer text-muted-foreground">
				{m.gtfs_rejected({ count: rejectedCount })}
			</summary>
			<dl class="mt-2 grid gap-1 text-muted-foreground sm:grid-cols-2">
				{#each Object.entries(rejectionReasons) as [reason, count] (reason)}
					<div class="flex justify-between gap-3">
						<dt class="break-words">{reason}</dt>
						<dd class="font-medium text-foreground">{count}</dd>
					</div>
				{/each}
			</dl>
		</details>
	{/if}
	{#if addError}
		<p class="text-destructive text-sm" role="alert">{addError}</p>
	{/if}
</div>
