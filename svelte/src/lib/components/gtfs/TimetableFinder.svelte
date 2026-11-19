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
	import Search from '@lucide/svelte/icons/search';
	import { createQueries } from '@tanstack/svelte-query';
	import type * as GeoJSON from 'geojson';
	import MapPreview from '#lib/components/widgets/MapPreview.svelte';
	import { FileUploadField } from '#lib/components/ui/file-dropzone/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import {
		gtfsCandidatesQuery,
		gtfsCheckOptions,
		gtfsDatasetsOptions,
		regionPreviewQuery,
		type RegionInput
	} from '#lib/api/queries.js';
	import { problemOf } from '#lib/api/submit.js';
	import { projectStore } from '#lib/stores/project.svelte.js';
	import {
		copyForYear,
		coversYear,
		sameNetworks,
		type Candidate,
		type Dataset,
		type QuickCheck
	} from '#lib/api/gtfs.js';
	import { settingsHref } from '#lib/nav/paths.js';
	import { regionPreviewable } from '#lib/region/previewable.js';
	import TimetableRow from './TimetableRow.svelte';
	import * as m from '#lib/paraglide/messages.js';

	let {
		projectId,
		region,
		year,
		added,
		onadd,
		onuploaded,
		onlink
	}: {
		projectId: string;
		region: RegionInput | null | undefined;
		/** The project's target year: a row whose latest copy misses it may offer an
		 *  earlier copy (with the deployment's Mobility Database token). */
		year: number;
		/** Feed ids already in the project. */
		added: ReadonlySet<string>;
		onadd: (candidate: Candidate, check: QuickCheck | undefined, copy?: Dataset) => void;
		onuploaded: (file: { path: string; filename: string }) => void;
		/** A pasted link to a GTFS zip: added as a timetable and checked like one;
		 * `false` when it is not a link that can be used. */
		onlink: (url: string) => boolean;
	} = $props();

	let link = $state('');
	/** Why the link in the box was not added: one the server never fetches, or
	 *  one with a key (a query string) this server cannot keep. */
	let linkProblem = $state<'refused' | 'key' | null>(null);

	let search = $state('');
	let q = $state('');
	$effect(() => {
		const value = search.trim();
		const timer = setTimeout(() => (q = value), 300);
		return () => clearTimeout(timer);
	});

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

	const checks = createQueries(() => ({
		queries: rows.map((r) =>
			gtfsCheckOptions(
				projectId,
				region,
				r.feed_id,
				synced && r.downloadable && (wideOpen || !wideIds.has(r.feed_id))
			)
		)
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
	// Earlier copies, asked for only where the latest one misses the study year.
	const misses = $derived(
		rows.filter((r) => {
			const data = checkOf.get(r.feed_id)?.data;
			return !!data?.service && !coversYear(data.service, year);
		})
	);
	const copies = createQueries(() => ({
		queries: misses.map((r) => gtfsDatasetsOptions(projectId, r.feed_id, true))
	}));
	const copyOf = $derived(
		new Map(
			misses.flatMap((r, i) => {
				const copy = copyForYear(copies[i]?.data?.datasets ?? [], year);
				return copy ? [[r.feed_id, copy] as const] : [];
			})
		)
	);
	const checked = $derived(checks.filter((c) => c.data || c.isError).length);
	const searching = $derived(q !== '');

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
	const enabledCount = $derived(
		rows.filter((r) => r.downloadable && (wideOpen || !wideIds.has(r.feed_id))).length
	);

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

{#snippet listed(candidate: Candidate)}
	{#if !searching && verdict(candidate) === 'pending'}
		<!-- A TimetableRow's box, unnamed until its check finds stops in the area. -->
		<li class="flex flex-wrap items-center gap-3 px-4 py-3" aria-hidden="true">
			<div class="min-w-0 flex-[1_1_18rem]">
				<div class="flex h-6 items-center"><Skeleton class="h-4 w-48 max-w-full" /></div>
				<div class="mt-0.5 flex h-5 items-center"><Skeleton class="h-3.5 w-72 max-w-full" /></div>
			</div>
			<Skeleton class="h-7 w-16" />
		</li>
	{:else}
		{@render row(candidate)}
	{/if}
{/snippet}

{#snippet row(candidate: Candidate)}
	{@const check = checkOf.get(candidate.feed_id)}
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
		onadd={() => onadd(candidate, check?.data)}
		older={copyOf.has(candidate.feed_id) ? year : null}
		onaddolder={() => onadd(candidate, check?.data, copyOf.get(candidate.feed_id))}
		onpoint={() => (pointed = candidate.feed_id)}
	/>
{/snippet}

<section
	aria-labelledby="gtfs-find"
	class="bg-card text-card-foreground space-y-4 rounded-xl border p-6 shadow-sm"
>
	<div class="flex flex-wrap items-end justify-between gap-3">
		<div>
			<h2 id="gtfs-find" class="text-base font-semibold">{m.gtfs_find_title()}</h2>
			<p class="text-muted-foreground mt-0.5 text-sm">{m.gtfs_find_hint_ranked()}</p>
		</div>
		<label
			class="border-input focus-within:ring-ring flex h-9 min-w-[14rem] flex-[0_1_20rem] items-center gap-2 rounded-md border px-3 focus-within:ring-2"
		>
			<Search class="text-muted-foreground size-4" aria-hidden="true" />
			<span class="sr-only">{m.gtfs_search_label()}</span>
			<input
				type="search"
				class="min-w-0 flex-1 bg-transparent text-sm outline-hidden"
				placeholder={m.gtfs_search_placeholder()}
				bind:value={search}
			/>
		</label>
	</div>

	{#if code === 'gtfs_no_study_area'}
		<InlineMessage
			variant="info"
			title={m.gtfs_no_study_area()}
			actionHref={settingsHref(projectId, 'region')}
			actionLabel={m.gtfs_set_region()}
		/>
	{:else if list.isError}
		<InlineMessage
			variant="error"
			title={m.gtfs_catalogue_unavailable()}
			onAction={() => list.refetch()}
			actionLabel={m.gtfs_try_again()}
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
			{#if unknownRows.length}
				<details class="rounded-lg border">
					<summary class="text-muted-foreground cursor-pointer px-4 py-3 text-sm">
						{m.gtfs_unchecked_group({ count: unknownRows.length })}
					</summary>
					<ul aria-label={m.gtfs_unchecked_timetables()} class="divide-y border-t">
						{#each unknownRows as candidate (candidate.feed_id)}
							{@render row(candidate)}
						{/each}
					</ul>
				</details>
			{/if}
			{#if wide.length}
				<details class="rounded-lg border" bind:open={wideOpen}>
					<summary class="text-muted-foreground cursor-pointer px-4 py-3 text-sm">
						{m.gtfs_wide_timetables()}
					</summary>
					{#if listedWide.length}
						<ul aria-label={m.gtfs_wide_timetables()} class="divide-y border-t">
							{#each listedWide as candidate (candidate.feed_id)}
								{@render row(candidate)}
							{/each}
						</ul>
					{/if}
					{#if waitingWide}
						<p class="text-muted-foreground border-t px-4 py-3 text-sm">
							{m.gtfs_checked({ count: checked, total: enabledCount })}
						</p>
					{:else if !listedWide.length && !unknownWide.length}
						<p class="text-muted-foreground border-t px-4 py-3 text-sm">{m.gtfs_wide_none()}</p>
					{/if}
					{#if unknownWide.length}
						<details class="border-t">
							<summary class="text-muted-foreground cursor-pointer px-4 py-3 text-sm">
								{m.gtfs_unchecked_group({ count: unknownWide.length })}
							</summary>
							<ul aria-label={m.gtfs_unchecked_timetables()} class="divide-y border-t">
								{#each unknownWide as candidate (candidate.feed_id)}
									{@render row(candidate)}
								{/each}
							</ul>
						</details>
					{/if}
				</details>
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
					class="flex min-w-0 flex-[1_1_16rem] flex-col gap-1.5"
					onsubmit={(event) => {
						event.preventDefault();
						const pasted = link.trim();
						if (!pasted) return;
						linkProblem = keyUnkept(pasted) ? 'key' : onlink(pasted) ? null : 'refused';
						if (!linkProblem) link = '';
					}}
				>
					<label for="gtfs-link" class="text-muted-foreground text-xs">{m.gtfs_link_label()}</label>
					<div class="flex gap-2">
						<Input
							id="gtfs-link"
							type="url"
							inputmode="url"
							placeholder={m.gtfs_link_placeholder()}
							aria-invalid={linkProblem ? true : undefined}
							aria-describedby={linkProblem ? 'gtfs-link-refused' : undefined}
							bind:value={link}
							oninput={() => (linkProblem = null)}
						/>
						<Button type="submit" size="sm" disabled={!link.trim()}>{m.gtfs_link_check()}</Button>
					</div>
					{#if linkProblem}
						<p id="gtfs-link-refused" class="text-destructive text-xs" role="alert">
							{linkProblem === 'key' ? m.gtfs_link_key_unkept() : m.gtfs_link_refused()}
						</p>
					{/if}
				</form>
				<div class="flex min-w-0 flex-[1_1_16rem] flex-col gap-1.5">
					<span class="text-muted-foreground text-xs">{m.gtfs_or_file()}</span>
					<FileUploadField kind="gtfs_zip" onuploaded={(file) => onuploaded(file)} />
				</div>
			</div>
		</section>
	{/if}
</section>
