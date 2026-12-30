<script lang="ts">
	// Finding timetables: the catalogue's feeds whose box crosses the study area,
	// ranked by how much of it they cover, each checked (four at a time). A feed
	// is listed once its check finds stops in the area; until then its place holds
	// an unnamed row of the same size, so the rows that land do not push down what
	// is below (the link and file box). One that cannot be checked from here folds
	// into a line, and one with none is left out. National and
	// international feeds wait, folded, until opened. A search lists every match
	// with its check. A network the catalogue lacks can be linked or uploaded, once
	// the list is in: a box offered under "Listing timetables…" was pushed down by
	// the list arriving, its field focused or not.
	import { createQueries } from '@tanstack/svelte-query';
	import type * as GeoJSON from 'geojson';
	import { debounced } from '#lib/async/debounced.svelte.js';
	import MapPreview from '#lib/components/widgets/MapPreview.svelte';
	import { FileField, type UploadedFile } from '#lib/components/upload/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Card } from '#lib/components/ui/card/index.js';
	import { Disclosure } from '#lib/components/ui/disclosure/index.js';
	import { Field } from '#lib/components/ui/field/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { SearchField } from '#lib/components/ui/search-field/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import {
		gtfsCandidatesQuery,
		gtfsCheckOptions,
		regionPreviewQuery,
		type RegionInput
	} from '#lib/api/queries.js';
	import { problemOf } from '#lib/api/submit.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import { sameNetworks, type Candidate } from '#lib/api/gtfs.js';
	import { settingLink } from '#lib/settings/registry.js';
	import { regionPreviewable } from '#lib/region/previewable.js';
	import TimetableRow from './TimetableRow.svelte';
	import * as m from '#lib/paraglide/messages.js';

	let {
		projectId,
		region,
		added,
		uploading = $bindable(false),
		onadd,
		onuploaded,
		onlink
	}: {
		projectId: string;
		region: RegionInput | null | undefined;
		/** Feed ids already in the project. */
		added: ReadonlySet<string>;
		/** While a timetable is being sent, which closing this would stop. */
		uploading?: boolean;
		onadd: (candidate: Candidate) => void;
		onuploaded: (file: UploadedFile) => void;
		/** A pasted link to a GTFS zip: added as a timetable and checked like one;
		 * `false` when it is not a link that can be used. */
		onlink: (url: string) => boolean;
	} = $props();

	let link = $state('');
	/** Why the link in the box was not added: one the server never fetches, or
	 *  one with a key (a query string) this server cannot keep. */
	let linkProblem = $state<'refused' | 'key' | null>(null);

	let search = $state('');
	const settledSearch = debounced(() => search.trim(), 300, '');
	const q = $derived(settledSearch.current);
	const searching = $derived(q !== '');

	// The server reads the SAVED draft's study area: ask once it is saved, so an
	// answer for the old area is never kept under the new one.
	const synced = $derived(projectStore.syncStatus === 'synced');
	const list = gtfsCandidatesQuery(() => ({ projectId, region, q, enabled: synced }));
	let wideOpen = $state(false);

	const current = $derived((list.data?.feeds ?? []).filter((r) => r.status === 'current'));
	const expired = $derived((list.data?.feeds ?? []).filter((r) => r.status === 'expired'));
	const wide = $derived(list.data?.wide ?? []);
	const rows = $derived([...current, ...expired, ...wide]);
	const wideIds = $derived(new Set(wide.map((r) => r.feed_id)));

	/** Asked of its publisher: a wide one only once they are opened. */
	const isChecked = (r: Candidate) => r.downloadable && (wideOpen || !wideIds.has(r.feed_id));
	const checks = createQueries(() => ({
		queries: rows.map((r) => gtfsCheckOptions(projectId, region, r.feed_id, synced && isChecked(r)))
	}));
	const checkOf = $derived(new Map(rows.map((r, i) => [r.feed_id, checks[i]])));
	const twins = $derived(
		sameNetworks(
			rows,
			new Map(
				rows.flatMap((r) => {
					const data = checkOf.get(r.feed_id)?.data;
					return data ? [[r.feed_id, data] as const] : [];
				})
			)
		)
	);
	const checked = $derived(checks.filter((c) => c.data || c.isError).length);

	/** What the page does with a row: list it (stops in the area), leave it out
	 *  (none), fold it (cannot be checked from here), or wait for its check. */
	function verdict(r: Candidate): 'listed' | 'none' | 'unknown' | 'pending' {
		if (!r.downloadable) return 'unknown';
		const c = checkOf.get(r.feed_id);
		if (c?.data) {
			const stops = c.data.stops_in_area;
			return stops == null ? 'unknown' : stops > 0 ? 'listed' : 'none';
		}
		return c?.isError ? 'unknown' : 'pending';
	}
	// Listed, or still checking: a row being checked keeps its place on the list.
	const onList = (r: Candidate) => verdict(r) === 'listed' || verdict(r) === 'pending';
	const listedCurrent = $derived(searching ? current : current.filter(onList));
	const listedExpired = $derived(searching ? expired : expired.filter(onList));
	const unknownRows = $derived(
		searching ? [] : [...current, ...expired].filter((r) => verdict(r) === 'unknown')
	);
	const waiting = $derived(
		!searching && [...current, ...expired].some((r) => verdict(r) === 'pending')
	);
	const listedWide = $derived(searching ? wide : wide.filter((r) => verdict(r) === 'listed'));
	const unknownWide = $derived(searching ? [] : wide.filter((r) => verdict(r) === 'unknown'));
	const waitingWide = $derived(
		wideOpen && !searching && wide.some((r) => verdict(r) === 'pending')
	);
	const enabledCount = $derived(rows.filter(isChecked).length);

	let pointed = $state<string | null>(null);
	const shown = $derived(pointed ?? listedCurrent[0]?.feed_id ?? null);
	const shownRow = $derived(rows.find((r) => r.feed_id === shown) ?? null);
	const points = $derived(
		(shown ? checkOf.get(shown)?.data?.stops : null) as GeoJSON.FeatureCollection | null | undefined
	);

	// The server keeps a link's key sealed apart from the project; one without a
	// ring to seal it refuses a link that has one, so the page says so first.
	function keyUnkept(url: string): boolean {
		if (list.data?.link_keys !== false) return false;
		try {
			return new URL(url).search.length > 1;
		} catch {
			return false;
		}
	}

	const preview = regionPreviewQuery(() =>
		regionPreviewable(region) ? (region as RegionInput) : null
	);
	const code = $derived(problemOf(list.error)?.code);
</script>

<!-- A TimetableRow's box, unnamed until its check finds stops in the area. -->
{#snippet unnamed()}
	<li class="flex flex-wrap items-center gap-3 px-4 py-3" aria-hidden="true">
		<div class="min-w-0 flex-[1_1_18rem]">
			<div class="flex h-6 items-center"><Skeleton class="h-4 w-48 max-w-full" /></div>
			<div class="mt-0.5 flex h-5 items-center"><Skeleton class="h-3.5 w-72 max-w-full" /></div>
		</div>
		<Skeleton class="h-7 w-16" />
	</li>
{/snippet}

{#snippet listed(candidate: Candidate)}
	{#if !searching && verdict(candidate) === 'pending'}
		{@render unnamed()}
	{:else}
		{@render row(candidate)}
	{/if}
{/snippet}

{#snippet row(candidate: Candidate)}
	{const check = $derived(checkOf.get(candidate.feed_id))}
	<TimetableRow
		{candidate}
		check={{
			data: check?.data,
			isPending: check ? check.isPending && check.fetchStatus !== 'idle' : false,
			isError: check?.isError ?? false,
			onAdd: problemOf(check?.error)?.code === 'gtfs_checked_on_add',
			refetch: () => check?.refetch()
		}}
		sameAs={twins.get(candidate.feed_id) ?? null}
		added={added.has(candidate.feed_id)}
		onadd={() => onadd(candidate)}
		onpoint={() => (pointed = candidate.feed_id)}
	/>
{/snippet}

{#snippet rowList(label: string, candidates: Candidate[])}
	<ul aria-label={label} class="divide-y border-t">
		{#each candidates as candidate (candidate.feed_id)}
			{@render row(candidate)}
		{/each}
	</ul>
{/snippet}

{#snippet unchecked(candidates: Candidate[], className?: string)}
	{#if candidates.length}
		<Disclosure
			boxed
			class={className}
			title={m.gtfs_unchecked_group({ count: candidates.length })}
		>
			{@render rowList(m.gtfs_unchecked_timetables(), candidates)}
		</Disclosure>
	{/if}
{/snippet}

<Card aria-labelledby="gtfs-find">
	<div class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<h2 id="gtfs-find" class="text-base font-semibold">{m.gtfs_find_title()}</h2>
			<p class="text-muted-foreground mt-0.5 text-sm">{m.gtfs_find_hint_ranked()}</p>
		</div>
		<SearchField
			bind:value={search}
			label={m.gtfs_search_label()}
			placeholder={m.gtfs_search_placeholder()}
			class="min-w-[14rem] flex-[0_1_20rem]"
		/>
	</div>

	{#if code === 'gtfs_no_study_area'}
		<InlineMessage
			variant="info"
			title={m.gtfs_no_study_area()}
			actionHref={settingLink(projectId, 'boundary')}
			actionLabel={m.gtfs_set_region()}
		/>
	{:else if list.isError}
		<InlineMessage
			variant="error"
			title={m.gtfs_catalogue_unavailable()}
			onAction={() => list.refetch()}
			actionLabel={m.try_again()}
		/>
	{:else}
		<figure class="space-y-2">
			<MapPreview
				regionGeometry={(preview.data?.geometry_geojson as GeoJSON.Geometry | null | undefined) ??
					null}
				bufferGeometry={(preview.data?.buffer_geojson as GeoJSON.Geometry | null | undefined) ??
					null}
				bbox={(list.data?.area_bbox as [number, number, number, number] | undefined) ?? null}
				loading={list.isPending}
				interactive={false}
				points={points ?? null}
				class="h-[260px] min-h-0"
			/>
			<!-- Its line is kept while empty: a caption arriving with the first check
				 would push the whole list down. -->
			<figcaption class="text-muted-foreground min-h-4 text-xs">
				{#if shownRow && points}{m.gtfs_map_stops_of({ name: shownRow.operator })}{/if}
			</figcaption>
		</figure>

		<p class="sr-only" aria-live="polite">
			{list.isPending ? '' : m.gtfs_checked({ count: checked, total: enabledCount })}
		</p>

		{#if list.isPending}
			<!-- Room for the list: on a phone the days and hours below were on screen, and
				 the list arriving pushed them off it. -->
			<ul class="divide-y rounded-lg border" aria-hidden="true">
				{#each [0, 1, 2] as i (i)}{@render unnamed()}{/each}
			</ul>
			<p class="text-muted-foreground text-sm">{m.gtfs_listing()}</p>
		{:else if rows.length === 0}
			<p class="text-muted-foreground text-sm">{q ? m.gtfs_no_matches() : m.gtfs_none_listed()}</p>
		{:else}
			{#if listedCurrent.length || listedExpired.length}
				<ul aria-label={m.gtfs_timetables()} class="divide-y rounded-lg border">
					{#each listedCurrent as candidate (candidate.feed_id)}
						{@render listed(candidate)}
					{/each}
					{#if listedExpired.length}
						<li class="text-muted-foreground bg-muted/40 px-4 py-2 text-xs">
							{m.gtfs_expired_group()}
						</li>
						{#each listedExpired as candidate (candidate.feed_id)}
							{@render listed(candidate)}
						{/each}
					{/if}
				</ul>
			{/if}
			{#if waiting}
				<p class="text-muted-foreground text-sm">
					{m.gtfs_checked({ count: checked, total: enabledCount })}
				</p>
			{:else if !searching && !listedCurrent.length && !listedExpired.length && !unknownRows.length}
				<p class="text-muted-foreground text-sm">{m.gtfs_none_listed()}</p>
			{/if}
			{@render unchecked(unknownRows)}
			{#if wide.length}
				<Disclosure boxed bind:open={wideOpen} title={m.gtfs_wide_timetables()}>
					{#if listedWide.length}
						{@render rowList(m.gtfs_wide_timetables(), listedWide)}
					{/if}
					{#if waitingWide}
						<p class="text-muted-foreground border-t px-4 py-3 text-sm">
							{m.gtfs_checked({ count: checked, total: enabledCount })}
						</p>
					{:else if !listedWide.length && !unknownWide.length}
						<p class="text-muted-foreground border-t px-4 py-3 text-sm">{m.gtfs_wide_none()}</p>
					{/if}
					{@render unchecked(unknownWide, 'rounded-none border-0 border-t')}
				</Disclosure>
			{/if}
		{/if}
	{/if}

	{#if !list.isPending}
		<section aria-labelledby="gtfs-own" class="bg-muted/40 space-y-3 rounded-lg border p-4">
			<div>
				<h3 id="gtfs-own" class="text-sm font-semibold">{m.gtfs_missing_network()}</h3>
				<p class="text-muted-foreground mt-0.5 text-sm">{m.gtfs_missing_network_hint()}</p>
			</div>
			<div class="flex flex-wrap gap-3">
				<form
					class="min-w-0 flex-[1_1_16rem]"
					onsubmit={(event) => {
						event.preventDefault();
						const pasted = link.trim();
						if (!pasted) return;
						linkProblem = keyUnkept(pasted) ? 'key' : onlink(pasted) ? null : 'refused';
						if (!linkProblem) link = '';
					}}
				>
					<Field
						id="gtfs-link"
						label={m.gtfs_link_label()}
						error={linkProblem &&
							(linkProblem === 'key' ? m.gtfs_link_key_unkept() : m.gtfs_link_refused())}
					>
						{#snippet children(field)}
							<div class="flex gap-2">
								<Input
									{...field}
									type="url"
									inputmode="url"
									placeholder={m.gtfs_link_placeholder()}
									bind:value={link}
									oninput={() => (linkProblem = null)}
								/>
								<Button type="submit" size="sm" disabled={!link.trim()}>
									{m.gtfs_link_check()}
								</Button>
							</div>
						{/snippet}
					</Field>
				</form>
				<Field id="gtfs-file" label={m.gtfs_or_file()} class="min-w-0 flex-[1_1_16rem]">
					{#snippet children(field)}
						<FileField
							{...field}
							kind="gtfs_zip"
							stored={null}
							onfile={onuploaded}
							bind:busy={uploading}
						/>
					{/snippet}
				</Field>
			</div>
		</section>
	{/if}
</Card>
