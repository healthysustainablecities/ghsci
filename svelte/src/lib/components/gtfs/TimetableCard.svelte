<script lang="ts">
	// One of the project's timetables. A catalogue feed is downloaded and checked
	// on the server when it is added (the card shows the progress); once ready,
	// the card pins the exact copy (its SHA-256, and its dataset when confirmed)
	// so a re-run reads the same file. Opening the page again asks for the same
	// download, which the server answers from its caches; so does a change of the
	// saved days, hours or area (`checkedFor`), whose check is then run again.
	// A pinned file that has changed since (a link's) can be pinned again.
	import X from '@lucide/svelte/icons/x';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Progress } from '#lib/components/ui/progress/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import {
		daysUntil,
		formatGtfsDate,
		outsideService,
		formatPicked,
		formatSpan,
		modeList,
		startDownload,
		type QuickCheck
	} from '#lib/api/gtfs.js';
	import { gtfsDownloadQuery } from '#lib/api/queries.js';
	import { problemOf, statusOf } from '#lib/api/submit.js';
	import type { GtfsSource } from '#lib/stores/project.svelte.js';
	import { formatBytes, formatDate, formatNumber } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		id,
		feed,
		projectId,
		latest = null,
		ownDays = null,
		analysed = [],
		checkedFor = '',
		onchange,
		onremove,
		onusedays
	}: {
		id: string;
		feed: GtfsSource;
		projectId: string;
		/** The catalogue's current copy (the row's quick check), for "newer copy". */
		latest?: QuickCheck | null;
		/** Days of its own, offered when it has no service on the shared ones. */
		ownDays?: { representative_date: string; date_range?: readonly string[] | null } | null;
		/** The days of the week the hours count (Monday to Friday, or one day). */
		analysed?: readonly string[];
		/** What the check reads from the saved draft (its days, hours, filters and
		 *  area), or null while the draft is not saved: checked again on a change. */
		checkedFor?: string | null;
		onchange: (next: GtfsSource) => void;
		onremove: () => void;
		onusedays: () => void;
	} = $props();

	type GtfsFetch = NonNullable<GtfsSource['params']['fetch']>;

	const name = $derived(feed.metadata.title || feed.params.fetch?.feed_id || '');
	const fetchSpec = $derived(feed.params.fetch);
	const fetched = $derived(
		fetchSpec?.provider === 'mobilitydatabase' || fetchSpec?.provider === 'url'
	);
	const linked = $derived(fetchSpec?.provider === 'url');

	let downloadId = $state<string | null>(null);
	let starting = $state(false);
	let startError = $state<unknown>(null);
	// The latest ask wins: an answer to an earlier one (for inputs changed since,
	// or the copy before "Use the newer copy") is dropped when it comes late.
	let asked = 0;

	// `spec`: the copy to download, which "Use the newer copy" gives before the
	// prop that carries it has changed.
	async function start(spec: GtfsFetch | undefined = fetchSpec): Promise<void> {
		if (!spec || (spec.provider !== 'mobilitydatabase' && spec.provider !== 'url')) return;
		const ask = ++asked;
		starting = true;
		startError = null;
		try {
			const started = await startDownload(
				projectId,
				spec.provider === 'url'
					? {
							provider: 'url',
							feed_id: spec.feed_id,
							url: spec.url ?? null,
							sha256: spec.sha256 ?? null
						}
					: {
							provider: 'mobilitydatabase',
							feed_id: spec.feed_id,
							dataset_id: spec.dataset_id ?? null
						}
			);
			if (ask !== asked) return;
			// The same download asked for again ("Try again", a restart): read it anew.
			if (started.id === downloadId) void download.refetch();
			else downloadId = started.id;
		} catch (error) {
			if (ask === asked) startError = error;
		} finally {
			if (ask === asked) starting = false;
		}
	}

	// Checked once the draft that holds it is saved, and again when what the
	// check reads changes.
	let checked: string | null = null;
	$effect(() => {
		if (checkedFor == null || checkedFor === checked) return;
		checked = checkedFor;
		void start();
	});

	const download = gtfsDownloadQuery(() => ({ projectId, downloadId }));
	const stage = $derived(download.data?.state ?? (starting || downloadId ? 'queued' : null));
	const facts = $derived(download.data?.feed ?? null);

	// The server forgot the download (a restart): ask for it again, once; a second
	// miss is a failure the card shows, with "Try again".
	let restarted = false;
	$effect(() => {
		if (!download.isError || statusOf(download.error) !== 404) return;
		if (restarted) startError = download.error;
		else {
			restarted = true;
			void start();
		}
	});

	// Pin the copy that was checked, once; never the facts of another copy.
	$effect(() => {
		if (!facts || !fetchSpec || fetchSpec.sha256) return;
		if (fetchSpec.dataset_id && facts.dataset_id && facts.dataset_id !== fetchSpec.dataset_id)
			return;
		onchange({
			...feed,
			params: {
				...feed.params,
				fetch: {
					...fetchSpec,
					sha256: facts.sha256,
					dataset_id: fetchSpec.dataset_id ?? facts.dataset_id ?? undefined
				}
			},
			metadata: { ...feed.metadata, retrieved_at: facts.retrieved_at }
		});
	});

	const differs = $derived(!!facts && !!fetchSpec?.sha256 && fetchSpec.sha256 !== facts.sha256);
	// Offered only to a copy pinned as the latest: the copy of the study year
	// ("Use the {year} copy") is the one the study measures.
	const newer = $derived(
		fetchSpec?.pinned_for !== 'study_year' &&
			((!!latest?.dataset_id &&
				!!fetchSpec?.dataset_id &&
				latest.dataset_id !== fetchSpec.dataset_id) ||
				differs)
	);
	const failed = $derived(stage === 'failed' || startError != null);
	const problem = $derived(download.data?.problem ?? problemOf(startError)?.code ?? null);
	// The pinned file changed (a link whose file was replaced): it can be pinned
	// again, to the file as it is now.
	const changed = $derived(failed && problem === 'gtfs_feed_changed');
	const percent = $derived(
		download.data?.total_bytes
			? Math.round((100 * download.data.done_bytes) / download.data.total_bytes)
			: null
	);
	const end = $derived(facts?.service?.end ?? null);
	const left = $derived(end ? daysUntil(end) : null);
	const servesNone = $derived(
		!!facts && facts.served_stops_in_area === 0 && (facts.stops_in_area ?? 0) > 0
	);
	const untimed = $derived(facts?.untimed_stops_in_area ?? 0);
	const pastService = $derived(!!facts && outsideService(facts));
	const licence = $derived(feed.metadata.license);

	function hostOf(url: string): string {
		try {
			return new URL(url).hostname;
		} catch {
			return url;
		}
	}

	function useNewer(): void {
		if (!fetchSpec) return;
		// The same feed (and link), unpinned, at the catalogue's current copy.
		const next: GtfsFetch = { provider: fetchSpec.provider, feed_id: fetchSpec.feed_id };
		if (fetchSpec.url) next.url = fetchSpec.url;
		if (latest?.dataset_id) next.dataset_id = latest.dataset_id;
		onchange({ ...feed, params: { ...feed.params, fetch: next } });
		downloadId = null;
		void start(next);
	}

	function repin(): void {
		if (!fetchSpec) return;
		// The same feed, link and copy, without the hash of the file that was there.
		const next: GtfsFetch = { ...fetchSpec };
		delete next.sha256;
		onchange({ ...feed, params: { ...feed.params, fetch: next } });
		downloadId = null;
		void start(next);
	}
</script>

<article
	{id}
	tabindex="-1"
	class="focus-visible:ring-ring flex flex-wrap items-start gap-3 rounded-lg border p-4 outline-hidden focus-visible:ring-2"
	aria-label={name}
>
	<div class="flex min-w-0 flex-[1_1_20rem] flex-col gap-1">
		<div class="flex flex-wrap items-center gap-2">
			<h3 class="text-sm font-semibold">{name}</h3>
			{#if stage === 'ready' && servesNone}
				<Badge variant="attention">{m.gtfs_needs_another_day()}</Badge>
			{:else if stage === 'ready'}
				<Badge variant="ok">{m.gtfs_ready()}</Badge>
			{/if}
			{#if stage === 'ready' && left != null && left >= 0 && left <= 30}
				<Badge variant="attention">{m.gtfs_ends_on({ date: formatGtfsDate(end as string) })}</Badge>
			{/if}
		</div>

		{#if !fetched}
			<p class="text-muted-foreground text-sm">
				{feed.params.source_path
					? m.gtfs_uploaded({ name: feed.metadata.short_name ?? name })
					: m.gtfs_from_transitland()}
			</p>
		{:else if failed}
			<p class="text-destructive text-sm" role="alert">
				{problem === 'gtfs_feed_changed'
					? m.gtfs_download_changed()
					: problem === 'gtfs_link_refused'
						? m.gtfs_link_refused()
						: problem === 'gtfs_service_day_invalid'
							? m.gtfs_days_invalid()
							: m.gtfs_download_failed()}
			</p>
		{:else if stage === 'downloading'}
			<Progress
				value={percent}
				max={100}
				aria-label={m.gtfs_downloading_named({ name })}
				class="h-1.5"
			/>
			<p class="text-muted-foreground text-sm tabular-nums">
				{percent != null
					? m.gtfs_downloading_percent({
							percent,
							size: formatBytes(download.data?.total_bytes ?? null)
						})
					: m.gtfs_downloading_bytes({ size: formatBytes(download.data?.done_bytes ?? 0) })}
			</p>
		{:else if stage === 'ready' && facts}
			{#if servesNone}
				<p class="text-sm">{m.gtfs_no_service_on_days()}</p>
			{:else}
				<p class="text-sm tabular-nums">
					{[
						facts.modes?.length ? modeList(facts.modes) : null,
						m.gtfs_stops_in_area({
							count: facts.served_stops_in_area,
							shown: formatNumber(facts.served_stops_in_area)
						}),
						facts.service
							? m.gtfs_runs({ span: formatSpan(facts.service.start, facts.service.end) })
							: null
					]
						.filter(Boolean)
						.join(' · ')}
				</p>
			{/if}
			{#if untimed > 0}
				<p class="text-sm">
					{m.gtfs_untimed_stops({ count: untimed, shown: formatNumber(untimed) })}
				</p>
			{/if}
			{#if pastService && facts.service}
				<p class="text-sm">
					{m.gtfs_days_outside_service({
						span: formatSpan(facts.service.start, facts.service.end)
					})}
				</p>
			{/if}
			{#if newer}
				<p class="text-sm">{m.gtfs_newer_copy()}</p>
			{/if}
			<p class="text-muted-foreground text-xs">
				{linked && fetchSpec?.url
					? m.gtfs_copy_from({
							date: formatDate(facts.retrieved_at),
							source: hostOf(fetchSpec.url)
						})
					: m.gtfs_copy_of({ date: formatDate(facts.retrieved_at) })} ·
				{#if licence?.startsWith('http')}
					<a class="underline" href={licence} target="_blank" rel="noreferrer">
						{m.gtfs_licence()}
					</a>
				{:else}
					{m.gtfs_licence_not_stated()}
				{/if}
			</p>
		{:else}
			<p class="text-muted-foreground flex items-center gap-1.5 text-sm">
				<Spinner class="size-3.5" aria-hidden="true" />{m.gtfs_checking_download()}
			</p>
		{/if}

		{#if failed || newer || (servesNone && ownDays)}
			<div class="mt-1 flex flex-wrap gap-2">
				{#if changed}
					<Button variant="outline" size="sm" onclick={repin}>{m.gtfs_use_newer()}</Button>
				{/if}
				{#if failed}
					<Button variant="outline" size="sm" onclick={() => void start()}>
						{m.gtfs_try_again()}
					</Button>
				{/if}
				{#if newer && !failed}
					<Button variant="outline" size="sm" onclick={useNewer}>{m.gtfs_use_newer()}</Button>
				{/if}
				{#if servesNone && ownDays}
					<Button size="sm" onclick={onusedays}>
						{m.gtfs_use_own_days({ span: formatPicked(ownDays, analysed) })}
					</Button>
				{/if}
			</div>
		{/if}
	</div>
	<Button variant="ghost" size="sm" aria-label={m.gtfs_remove_named({ name })} onclick={onremove}>
		<X aria-hidden="true" />{m.gtfs_remove()}
	</Button>
</article>
