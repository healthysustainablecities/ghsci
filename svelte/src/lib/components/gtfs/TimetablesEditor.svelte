<script lang="ts">
	// Settings › Public transport: the project's timetables, finding more, and the
	// days and hours they are measured in. Everything is written to the draft; the
	// server reads the saved draft for the study area, the checks and the days.
	import Plus from '@lucide/svelte/icons/plus';
	import { tick } from 'svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { gtfsCheckOptions, gtfsDaysQuery } from '#lib/api/queries.js';
	import {
		linkCitation,
		storedLink,
		type Candidate,
		type Dataset,
		type QuickCheck
	} from '#lib/api/gtfs.js';
	import { projectStore, type GtfsSource } from '#lib/stores/project.svelte.js';
	import { createQueries } from '@tanstack/svelte-query';
	import DayAndHours from './DayAndHours.svelte';
	import TimetableCard from './TimetableCard.svelte';
	import TimetableFinder from './TimetableFinder.svelte';
	import * as m from '#lib/paraglide/messages.js';

	const LOADER = 'gtfs_loader';
	// The knobs every timetable must state alike (`_GTFS_APPLY_WINDOW_KNOBS` in the
	// resolver): a new one takes the first one's.
	const SHARED = [
		'time_window',
		'service_days',
		'route_types',
		'agency_ids',
		'interpolate_stop_times',
		'legacy_no_direction_split'
	] as const;

	const projectId = $derived(projectStore.id);
	const region = $derived(projectStore.config.region);
	const feeds = $derived(projectStore.config.sources?.gtfs ?? []);
	const added = $derived(
		new Set(feeds.flatMap((f) => (f.params.fetch ? [f.params.fetch.feed_id] : [])))
	);

	// What a timetable's full check reads from the saved draft: every timetable's
	// days, hours and filters (the pinned copy aside), the area, method and year.
	// Null while the draft is unsaved, so a card checks what the server will read.
	const checkedFor = $derived(
		projectStore.syncStatus === 'synced'
			? JSON.stringify([
					region,
					projectStore.config.methodology,
					projectStore.config.target_year,
					feeds.map((f) => ({ ...f.params, fetch: undefined }))
				])
			: null
	);

	let finding = $state(false);
	const showFinder = $derived(feeds.length === 0 || finding);

	const days = gtfsDaysQuery(() => ({
		projectId,
		draft: { gtfs: feeds, region, methodology: projectStore.config.methodology },
		enabled: !!projectId && projectStore.syncStatus === 'synced'
	}));

	// The catalogue's current copy of each pinned catalogue feed, for "Use the
	// newer copy" (the same cached checks the list makes): asked once per feed,
	// however often it is listed.
	const newerFor = $derived([
		...new Set(
			feeds.flatMap(({ params: { fetch } }) =>
				fetch?.provider === 'mobilitydatabase' && fetch.dataset_id ? [fetch.feed_id] : []
			)
		)
	]);
	const latest = createQueries(() => ({
		queries: newerFor.map((feedId) =>
			gtfsCheckOptions(projectId, region, feedId, projectStore.syncStatus === 'synced')
		)
	}));
	const latestOf = (feed: GtfsSource) =>
		latest[newerFor.indexOf(feed.params.fetch?.feed_id ?? '')]?.data ?? null;

	// Each card's key. A card holds its timetable's download and check, so its key
	// stays with the timetable: every change this page makes (an edit, the pin, a
	// newer copy, another timetable removed) carries the keys over. A list the
	// page did not write (a draft loaded) is keyed by what names each feed and its
	// place among the timetables of the same feed (two copies of one feed are two
	// timetables), never by its index alone.
	let carried = $state.raw<{ list: GtfsSource[]; keys: string[] } | null>(null);
	let made = 0;
	const keys = $derived(
		carried?.list === feeds && carried.keys.length === feeds.length ? carried.keys : keyed(feeds)
	);

	function keyed(list: readonly GtfsSource[]): string[] {
		// A plain record: a count kept while the keys are made, never rendered.
		const seen: Record<string, number> = {};
		return list.map(({ params: { fetch, source_path } }) => {
			const name = fetch ? `${fetch.provider}:${fetch.feed_id}` : `file:${source_path ?? ''}`;
			seen[name] = (seen[name] ?? -1) + 1;
			return `${name}#${seen[name]}`;
		});
	}

	function write(next: GtfsSource[], nextKeys: string[] = keys): void {
		projectStore.config.sources = { ...projectStore.config.sources, gtfs: next };
		carried = {
			list: projectStore.config.sources.gtfs ?? [],
			keys: nextKeys.length === next.length ? nextKeys : keyed(next)
		};
	}

	function inherited(): GtfsSource['params'] {
		const first = feeds[0]?.params;
		if (!first) return {};
		const params: Record<string, unknown> = {};
		const from = first as Record<string, unknown>;
		for (const knob of SHARED) if (from[knob] !== undefined) params[knob] = from[knob];
		const sameDays = feeds.every(
			(f) =>
				f.params.representative_date === first.representative_date &&
				String(f.params.date_range) === String(first.date_range)
		);
		if (sameDays && first.representative_date) {
			params.representative_date = first.representative_date;
			if (first.date_range) params.date_range = first.date_range;
		}
		return params as GtfsSource['params'];
	}

	async function append(entry: GtfsSource): Promise<void> {
		write([...feeds, entry], [...keys, `added-${made++}`]);
		finding = false;
		await tick();
		document.getElementById(`gtfs-card-${feeds.length - 1}`)?.focus();
	}

	function addCandidate(candidate: Candidate, check: QuickCheck | undefined, copy?: Dataset): void {
		const dataset = copy?.id ?? check?.dataset_id;
		void append({
			loader: LOADER,
			preset: null,
			params: {
				...inherited(),
				fetch: {
					provider: 'mobilitydatabase',
					feed_id: candidate.feed_id,
					...(dataset ? { dataset_id: dataset } : {}),
					// The copy of the study year stays it: no newer copy is offered.
					...(copy ? { pinned_for: 'study_year' as const } : {})
				}
			},
			metadata: {
				title: candidate.operator,
				attribution: candidate.operator,
				license: candidate.license_url ?? 'Unknown',
				citations: [`https://mobilitydatabase.org/feeds/gtfs/${candidate.feed_id}`]
			}
		});
	}

	function addUpload(file: { path: string; filename: string }): void {
		const title = file.filename.replace(/\.zip$/i, '');
		void append({
			loader: LOADER,
			preset: null,
			params: { ...inherited(), source_path: file.path },
			metadata: {
				title,
				attribution: title,
				license: 'Unknown',
				citations: [file.filename],
				short_name: file.filename
			}
		});
	}

	function addLink(typed: string): boolean {
		// Stored as the browser reads it, which the draft's save takes.
		const url = storedLink(typed);
		if (!url) return false;
		// A link already listed is not added twice (one feed twice stops the run's
		// writer): its card is shown instead.
		const listed = feeds.findIndex((f) => storedLink(f.params.fetch?.url ?? '') === url);
		if (listed >= 0) {
			finding = false;
			void tick().then(() => document.getElementById(`gtfs-card-${listed}`)?.focus());
			return true;
		}
		const citation = linkCitation(url);
		const parsed = new URL(citation);
		let name = parsed.pathname.split('/').pop() || parsed.hostname;
		try {
			name = decodeURIComponent(name);
		} catch {
			// A malformed escape: the name as written.
		}
		void append({
			loader: LOADER,
			preset: null,
			params: {
				...inherited(),
				fetch: { provider: 'url', feed_id: `link-${crypto.randomUUID().slice(0, 8)}`, url }
			},
			metadata: {
				title: name.replace(/\.zip$/i, ''),
				attribution: name,
				license: 'Unknown',
				citations: [citation]
			}
		});
		return true;
	}

	function useOwnDays(index: number): void {
		const own = days.data?.pick?.per_feed?.[index];
		if (!own) return;
		write(
			feeds.map((f, i) => {
				if (i !== index) return f;
				const params = { ...f.params, representative_date: own.representative_date };
				if (own.date_range) params.date_range = [own.date_range[0], own.date_range[1]];
				else delete params.date_range;
				return { ...f, params };
			})
		);
	}
</script>

<div class="space-y-6">
	{#if feeds.length}
		<section
			aria-labelledby="gtfs-yours"
			class="bg-card text-card-foreground space-y-3 rounded-xl border p-6 shadow-sm"
		>
			<h2 id="gtfs-yours" class="text-base font-semibold">{m.gtfs_yours()}</h2>
			{#each feeds as feed, i (keys[i])}
				<TimetableCard
					id={`gtfs-card-${i}`}
					{feed}
					{projectId}
					latest={latestOf(feed)}
					ownDays={days.data?.pick?.per_feed?.[i] ?? null}
					analysed={days.data?.hours.days ?? []}
					{checkedFor}
					onchange={(next) => write(feeds.map((f, j) => (j === i ? next : f)))}
					onremove={() =>
						write(
							feeds.filter((_, j) => j !== i),
							keys.filter((_, j) => j !== i)
						)}
					onusedays={() => useOwnDays(i)}
				/>
			{/each}
			{#if !finding}
				<Button variant="outline" size="sm" aria-expanded={false} onclick={() => (finding = true)}>
					<Plus aria-hidden="true" />{m.gtfs_add_another()}
				</Button>
			{/if}
		</section>
	{/if}

	{#if showFinder}
		<TimetableFinder
			{projectId}
			{region}
			year={projectStore.config.target_year ?? new Date().getFullYear()}
			{added}
			onadd={addCandidate}
			onuploaded={addUpload}
			onlink={addLink}
		/>
	{/if}

	<DayAndHours {feeds} days={days.data} error={days.error} onchange={write} />
</div>
