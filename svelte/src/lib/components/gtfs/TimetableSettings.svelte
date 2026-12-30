<script lang="ts">
	// The project's timetables, finding more, and the
	// days and hours they are measured in. Everything is written to the draft; the
	// server reads the saved draft for the study area, the checks and the days.
	import Plus from '@lucide/svelte/icons/plus';
	import { tick } from 'svelte';
	import Setting from '#lib/components/settings/Setting.svelte';
	import SettingsGroup from '#lib/components/settings/SettingsGroup.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import type { UploadedFile } from '#lib/components/upload/index.js';
	import { gtfsDaysQuery } from '#lib/api/queries.js';
	import { linkCitation, sameDays, storedLink, type Candidate } from '#lib/api/gtfs.js';
	import { namesOf } from '#lib/settings/files.js';
	import { offerUndo, withdrawUndo } from '#lib/settings/undo.js';
	import { projectStore, type GtfsSource } from '#lib/stores/project.svelte.js';
	import DayAndHours from './DayAndHours.svelte';
	import TimetableCard from './TimetableCard.svelte';
	import TimetableFinder from './TimetableFinder.svelte';
	import * as m from '#lib/paraglide/messages.js';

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
	let uploading = $state(false);
	const showFinder = $derived(feeds.length === 0 || finding);

	const days = gtfsDaysQuery(() => ({
		projectId,
		draft: { gtfs: feeds, region, methodology: projectStore.config.methodology },
		enabled: !!projectId && projectStore.syncStatus === 'synced'
	}));

	// Each card's key. A card holds its timetable's download and check, so its key
	// stays with the timetable: every change this page makes (an edit, another
	// timetable removed) carries the keys over. A list the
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
		withdrawUndo(); // Its place and its hours are those of the list as it was.
		projectStore.config.sources = { ...projectStore.config.sources, gtfs: next };
		carried = {
			list: projectStore.config.sources.gtfs ?? [],
			keys: nextKeys.length === next.length ? nextKeys : keyed(next)
		};
	}

	function remove(index: number): void {
		const before = { list: $state.snapshot(feeds) as GtfsSource[], keys };
		const removed = before.list[index];
		write(
			feeds.filter((_, i) => i !== index),
			keys.filter((_, i) => i !== index)
		);
		// The server drops a pasted link's key with the link, so it could not be put back
		// as it was.
		if (removed.params.fetch?.provider === 'url') return;
		const name = removed.metadata.title || removed.params.fetch?.feed_id || '';
		offerUndo(m.gtfs_removed({ name }), () =>
			write((projectStore.config.sources.gtfs ?? []).toSpliced(index, 0, removed), before.keys)
		);
	}

	function inherited(): GtfsSource['params'] {
		const first = feeds[0]?.params;
		if (!first) return {};
		const params: Record<string, unknown> = {};
		const from = first as Record<string, unknown>;
		for (const knob of SHARED) if (from[knob] !== undefined) params[knob] = from[knob];
		if (sameDays(feeds) && first.representative_date) {
			params.representative_date = first.representative_date;
			if (first.date_range) params.date_range = first.date_range;
		}
		return params as GtfsSource['params'];
	}

	/** Closes the finder on the timetable it led to, unless it is sending another. */
	async function show(index: number): Promise<void> {
		finding = uploading;
		await tick();
		document.getElementById(`gtfs-card-${index}`)?.focus();
	}

	function append(entry: Omit<GtfsSource, 'loader' | 'preset'>): void {
		const next = {
			loader: 'gtfs_loader',
			preset: null,
			...entry,
			params: { ...inherited(), ...entry.params }
		};
		write([...feeds, next], [...keys, `added-${made++}`]);
		void show(feeds.length - 1);
	}

	// The latest copy: which one a run reads is the project's source pin, moved
	// on by "Check for source updates".
	function addCandidate(candidate: Candidate): void {
		append({
			params: { fetch: { provider: 'mobilitydatabase', feed_id: candidate.feed_id } },
			metadata: {
				title: candidate.operator,
				attribution: candidate.operator,
				license: candidate.license_url ?? 'Unknown',
				citations: [`https://mobilitydatabase.org/feeds/gtfs/${candidate.feed_id}`]
			}
		});
	}

	function addUpload(file: UploadedFile): void {
		uploading = false;
		const title = file.filename.replace(/\.zip$/i, '');
		append({
			params: { source_path: file.path },
			metadata: {
				title,
				attribution: title,
				license: 'Unknown',
				citations: [file.filename]
			},
			...namesOf(file)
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
			void show(listed);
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
		append({
			params: {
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

<SettingsGroup>
	<Setting id="timetables">
		{#each feeds as feed, i (keys[i])}
			<TimetableCard
				id="gtfs-card-{i}"
				{feed}
				{projectId}
				ownDays={days.data?.pick?.per_feed?.[i] ?? null}
				analysed={days.data?.hours.days ?? []}
				{checkedFor}
				onchange={(next) => write(feeds.map((f, j) => (j === i ? next : f)))}
				onremove={() => remove(i)}
				onusedays={() => useOwnDays(i)}
			/>
		{/each}
		{#if !showFinder}
			<Button variant="outline" size="sm" aria-expanded={false} onclick={() => (finding = true)}>
				<Plus aria-hidden="true" />{m.gtfs_add_another()}
			</Button>
		{/if}
	</Setting>
</SettingsGroup>

{#if showFinder}
	<TimetableFinder
		{projectId}
		{region}
		{added}
		bind:uploading
		onadd={addCandidate}
		onuploaded={addUpload}
		onlink={addLink}
	/>
{/if}

<div class="max-w-2xl">
	<SettingsGroup>
		<Setting id="timetable-days">
			<DayAndHours {feeds} days={days.data} error={days.error} onchange={write} />
		</Setting>
	</SettingsGroup>
</div>
