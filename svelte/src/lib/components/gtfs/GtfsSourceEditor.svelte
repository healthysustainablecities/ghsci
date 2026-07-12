<script lang="ts">
	import { uploadFile } from '$lib/api/uploads';
	import { uploadProfilesQuery } from '$lib/api/queries';
	import { regionPreviewQuery, type RegionInput } from '$lib/api/queries';
	import { regionPreviewable as previewable } from '$lib/region/previewable';
	import {
		discoverVerifiedGtfs,
		preflightGtfs,
		type GtfsPreflightResponse,
		type GtfsProvider,
		type TimeWindow,
		type GtfsVerifiedCandidate,
		type GtfsVerifiedDiscoveryResponse
	} from '$lib/api/gtfs';
	import { projectStore, type GtfsMetadata, type GtfsSource } from '$lib/stores/project.svelte';
	import { SvelteSet } from 'svelte/reactivity';
	import GtfsDiscoveryPanel from './GtfsDiscoveryPanel.svelte';
	import GtfsFeedList from './GtfsFeedList.svelte';
	import GtfsServiceDateControl from './GtfsServiceDateControl.svelte';
	import GtfsAnalysisWindowControl from './GtfsAnalysisWindowControl.svelte';
	import GtfsSourceModeControl from './GtfsSourceModeControl.svelte';
	import GtfsUploadPanel from './GtfsUploadPanel.svelte';

	const LOADER = 'gtfs_loader';
	type GtfsSourceMode = 'upload' | 'fetch';

	let mode = $state<GtfsSourceMode>('fetch');
	let provider = $state<GtfsProvider>('mobilitydatabase');
	let uploading = $state(false);
	let uploadError = $state<string | null>(null);
	let addError = $state<string | null>(null);
	let verifiedDiscovery = $state<GtfsVerifiedDiscoveryResponse | null>(null);
	let verifying = $state(false);
	let verifyError = $state<string | null>(null);
	let preflights = $state<Record<string, GtfsPreflightResponse>>({});
	const pendingKeys = new SvelteSet<string>();
	const pendingCandidateIds = new SvelteSet<string>();
	let requestSequences = $state<Record<string, number>>({});
	let lastSearchKey = $state<string | null>(null);

	const feeds = $derived(projectStore.config.sources.gtfs ?? []);

	function todayYyyymmdd(): string {
		const d = new Date();
		const y = d.getFullYear();
		const m = String(d.getMonth() + 1).padStart(2, '0');
		const day = String(d.getDate()).padStart(2, '0');
		return `${y}${m}${day}`;
	}

	let serviceDate = $state(todayYyyymmdd());
	$effect(() => {
		const configured = feeds[0]?.params.representative_date;
		if (configured && configured !== serviceDate) serviceDate = configured;
		if (feeds.length > 0 && !configured && serviceDate) {
			writeFeeds(feeds.map((f) => withDate(f, serviceDate)));
		}
	});
	const hasServiceDate = $derived(/^\d{8}$/.test(serviceDate));

	const profiles = uploadProfilesQuery();
	const gtfsProfile = $derived(
		(profiles.data as Record<string, { accept: string; max_size_bytes: number }> | undefined)?.[
			'gtfs_zip'
		]
	);

	function writeFeeds(next: GtfsSource[]): void {
		projectStore.config.sources.gtfs = next;
	}

	function withDate(feed: GtfsSource, date: string): GtfsSource {
		return { ...feed, params: { ...feed.params, representative_date: date || undefined } };
	}

	// The reduction knobs the preflight/discovery ENDPOINTS accept, read off a feed's
	// params. All three callers below need the identical six, and spelling them out three
	// times is how one of them ends up sending `weekday_am_peak` while the project measures
	// Saturdays — which is exactly the bug `runVerifiedDiscovery` had.
	//
	// NOT `APPLY_WINDOW_KNOBS`: that list is the seven the RESOLVER requires feeds to agree
	// on, and it includes `legacy_no_direction_split`, which neither request body declares.
	// Both bodies are `extra="forbid"` (api/routes/gtfs.py), so spreading the apply knobs
	// into a request would 422 — and since `inheritedWindowParams()` returns
	// `Record<string, unknown>`, TypeScript would not catch it. Two lists, on purpose.
	function endpointWindowParams(params: GtfsSource['params'] | undefined) {
		return {
			time_window: params?.time_window ?? 'weekday_am_peak',
			date_range: params?.date_range ?? null,
			service_days: params?.service_days ?? null,
			route_types: params?.route_types ?? null,
			agency_ids: params?.agency_ids ?? null,
			interpolate_stop_times: params?.interpolate_stop_times ?? false
		};
	}

	function feedKey(feed: GtfsSource): string {
		const params = feed.params;
		const source = params.source_path
			? { source_path: params.source_path }
			: params.fetch
				? { fetch: params.fetch }
				: { title: feed.metadata.title };
		// Spread LAST: key order is preserved byte-for-byte, so cached keys don't churn.
		return JSON.stringify({
			source,
			representative_date: params.representative_date ?? serviceDate,
			bbox: bbox ?? null,
			...endpointWindowParams(params)
		});
	}

	function setPending(key: string, pending: boolean): void {
		if (pending) pendingKeys.add(key);
		else pendingKeys.delete(key);
	}

	function setCandidatePending(id: string, pending: boolean): void {
		if (pending) pendingCandidateIds.add(id);
		else pendingCandidateIds.delete(id);
	}

	function requireServiceDate(): boolean {
		if (hasServiceDate) {
			addError = null;
			return true;
		}
		addError = 'Choose a representative service date before adding a GTFS feed.';
		return false;
	}

	async function runPreflight(feed: GtfsSource): Promise<GtfsPreflightResponse> {
		const key = feedKey(feed);
		const sequence = (requestSequences[key] ?? 0) + 1;
		requestSequences = { ...requestSequences, [key]: sequence };
		setPending(key, true);
		try {
			const result = await preflightGtfs({
				...(feed.params.source_path ? { source_path: feed.params.source_path } : {}),
				...(feed.params.fetch ? { fetch: feed.params.fetch } : {}),
				representative_date: feed.params.representative_date ?? serviceDate,
				...endpointWindowParams(feed.params),
				...(bbox ? { bbox } : {})
			});
			if (requestSequences[key] === sequence) {
				preflights = { ...preflights, [key]: result };
			}
			return result;
		} catch (e) {
			// `preflightGtfs` THROWS on a non-2xx. Without this catch the rejection was
			// unhandled and `preflights[key]` kept its PREVIOUS (green) result — so a
			// window the backend 422s on left the feed badge reading "Ready" and readiness
			// reading "Configured.", right up until Apply failed. Surface the failure.
			const failed: GtfsPreflightResponse = {
				status: 'error',
				errors: [e instanceof Error ? e.message : 'GTFS preflight failed.'],
				warnings: [],
				suggested_dates: [],
				summary: emptyPreflightSummary()
			};
			if (requestSequences[key] === sequence) {
				preflights = { ...preflights, [key]: failed };
			}
			return failed;
		} finally {
			if (requestSequences[key] === sequence) {
				setPending(key, false);
			}
		}
	}

	function emptyPreflightSummary(): GtfsPreflightResponse['summary'] {
		return {
			feed_title: null,
			agency_names: [],
			service_start_date: null,
			service_end_date: null,
			active_service_count: 0,
			active_trip_count: 0,
			in_window_trip_count: 0,
			stop_count: 0,
			usable_stop_count: 0,
			usable_stop_count_in_aoi: 0,
			served_stop_count: 0,
			served_stop_count_in_aoi: 0,
			in_window_trip_count_in_aoi: 0,
			route_types: [],
			agencies: [],
			direction_split_usable: false
		};
	}

	// No try/catch: `runPreflight` swallows the throw and returns a `failed` result whose
	// `errors[0]` IS the message this used to build from the exception. Nothing outside its
	// try/catch can throw, so a catch here is dead.
	async function runPreflightAndAllow(feed: GtfsSource): Promise<boolean> {
		const result = await runPreflight(feed);
		if (result.status === 'error') {
			addError = result.errors[0] ?? 'This GTFS feed cannot be used for the selected date.';
			return false;
		}
		addError = null;
		return true;
	}

	async function onAddFile(file: File): Promise<void> {
		if (!requireServiceDate()) return;
		uploading = true;
		uploadError = null;
		try {
			const r = await uploadFile(file, 'gtfs_zip');
			const title = r.filename.replace(/\.zip$/i, '');
			const feed: GtfsSource = {
				loader: LOADER,
				preset: null,
				params: {
					source_path: r.path,
					representative_date: serviceDate,
					...inheritedWindowParams()
				},
				metadata: {
					title,
					attribution: title,
					license: 'Unknown',
					citations: [r.filename],
					short_name: r.filename
				}
			};
			if (await runPreflightAndAllow(feed)) writeFeeds([...feeds, feed]);
			else uploadError = addError;
		} catch (e) {
			uploadError = e instanceof Error ? e.message : 'Upload failed';
		} finally {
			uploading = false;
		}
	}

	async function onAddCandidate(c: GtfsVerifiedCandidate): Promise<void> {
		if (!requireServiceDate()) return;
		if (pendingCandidateIds.has(c.id) || addedFeedIds.has(c.id)) return;
		setCandidatePending(c.id, true);
		const feed: GtfsSource = {
			loader: LOADER,
			preset: null,
			params: {
				fetch: {
					provider: c.provider,
					feed_id: c.id,
					...(c.download_url ? { download_url: c.download_url } : {})
				},
				representative_date: serviceDate,
				...inheritedWindowParams()
			},
			metadata: {
				title: c.name,
				attribution: c.operator || c.name,
				license: c.license || 'Unknown',
				citations: [c.location || c.provider]
			}
		};
		try {
			writeFeeds([...feeds, feed]);
			// Do NOT seed `preflights[feedKey(feed)]` with the discovery result. The added
			// feed INHERITS the project-wide knobs (date_range, route_types, ...) via
			// `inheritedWindowParams()`, and `feedKey` includes them — so the seeded key
			// matched, the $effect below skipped the feed as "already checked", and a
			// GREEN badge computed under different params was cached permanently. The feed
			// is re-preflighted against its real params instead.
			addError = null;
		} finally {
			setCandidatePending(c.id, false);
		}
	}

	async function runVerifiedDiscovery(): Promise<void> {
		if (!requireServiceDate() || !bbox) return;
		verifying = true;
		verifyError = null;
		addError = null;
		try {
			const result = await discoverVerifiedGtfs({
				provider,
				bbox,
				representative_date: serviceDate,
				// The CONFIGURED knobs, not hardcoded defaults. Discovery preflights each
				// candidate, so verifying against `weekday_am_peak` / no date_range while the
				// project measures (say) Saturdays over a date span marks feeds "verified"
				// that the loader then rejects. These are the values the added feed will
				// inherit, so verify against them.
				...endpointWindowParams(feeds[0]?.params),
				country_code: region?.country_code ?? null
			});
			verifiedDiscovery = result;
			lastSearchKey = discoveryKey;
		} catch (e) {
			verifyError = e instanceof Error ? e.message : 'Verified GTFS search failed.';
		} finally {
			verifying = false;
		}
	}

	function removeFeed(i: number): void {
		writeFeeds(feeds.filter((_, idx) => idx !== i));
	}

	function setMeta(i: number, meta: Partial<GtfsMetadata>): void {
		writeFeeds(
			feeds.map((f, idx) => (idx === i ? { ...f, metadata: { ...f.metadata, ...meta } } : f))
		);
	}

	// The apply-window knobs are per-entry in the backend but logically PROJECT-WIDE:
	// the resolver requires every feed to declare the same value and raises
	// UnresolvableConfigError otherwise (`_GTFS_APPLY_WINDOW_KNOBS`). So a feed added
	// LATER must inherit whatever the existing feeds already carry — otherwise setting
	// a window and then adding a second feed makes the project unapplyable.
	//
	// Deliberately keyed off the BACKEND's list, not this editor's controls: a project
	// authored in YAML (or the bundled example) may carry `date_range`, `route_types`
	// etc. that this editor never surfaces, and those must be inherited too.
	// Mirrors `_GTFS_APPLY_WINDOW_KNOBS` in `orchestration/resolver/apply_resolution.py`.
	const APPLY_WINDOW_KNOBS = [
		'time_window',
		'date_range',
		'service_days',
		'route_types',
		'agency_ids',
		'interpolate_stop_times',
		'legacy_no_direction_split'
	] as const;

	function inheritedWindowParams(): Record<string, unknown> {
		const first = feeds[0]?.params as Record<string, unknown> | undefined;
		// The FIRST feed: persist the window the control is already displaying. Omitting
		// it is a valid config (the backend defaults to weekday_am_peak) but readiness
		// then reports "needs attention" for a feed whose window the UI is showing right
		// next to the warning — so write what we display.
		if (!first) return { time_window: timeWindow };
		return Object.fromEntries(
			APPLY_WINDOW_KNOBS.filter((k) => first[k] !== undefined).map((k) => [k, first[k]])
		);
	}

	const timeWindow = $derived(feeds[0]?.params.time_window ?? 'weekday_am_peak');

	function setTimeWindow(next: TimeWindow): void {
		const updated = feeds.map((f) => ({
			...f,
			params: { ...f.params, time_window: next }
		}));
		writeFeeds(updated);
		for (const feed of updated) void runPreflight(feed);
	}

	function setRepDate(iso: string): void {
		serviceDate = iso;
		const next = feeds.map((f) => withDate(f, iso));
		writeFeeds(next);
		if (/^\d{8}$/.test(iso)) {
			for (const feed of next) void runPreflight(feed);
		}
	}

	const region = $derived(projectStore.config.region as RegionInput | null | undefined);
	const directBbox = $derived(
		region?.kind === 'bounds' && Array.isArray(region.bbox) && region.bbox.length === 4
			? (region.bbox as [number, number, number, number])
			: undefined
	);
	const regionPreview = regionPreviewQuery(() =>
		!directBbox && previewable(region) ? (region as RegionInput) : null
	);
	const bbox = $derived(
		directBbox ??
			(regionPreview.data as { bbox?: [number, number, number, number] } | undefined)?.bbox
	);
	const discoveryKey = $derived(
		JSON.stringify({
			provider,
			bbox: bbox ?? null,
			representative_date: serviceDate,
			country_code: region?.country_code ?? null
		})
	);
	$effect(() => {
		if (lastSearchKey && lastSearchKey !== discoveryKey) {
			verifiedDiscovery = null;
			verifyError = null;
			lastSearchKey = null;
		}
	});
	const candidates = $derived(verifiedDiscovery?.feeds ?? []);
	const addedFeedIds = $derived(
		new Set(
			feeds
				.map((f) => f.params.fetch?.feed_id)
				.filter((id): id is string => typeof id === 'string' && id.length > 0)
		)
	);

	$effect(() => {
		if (!hasServiceDate || feeds.length === 0) return;
		for (const feed of feeds) {
			const key = feedKey(feed);
			if (!preflights[key] && !pendingKeys.has(key)) void runPreflight(feed);
		}
	});
</script>

<div class="space-y-6">
	<GtfsSourceModeControl value={mode} onchange={(next) => (mode = next)} />

	<GtfsServiceDateControl
		value={serviceDate}
		error={addError && !hasServiceDate ? addError : null}
		onchange={setRepDate}
	/>

	{#if feeds.length > 0}
		<GtfsAnalysisWindowControl value={timeWindow} onchange={setTimeWindow} />
	{/if}

	{#if mode === 'upload'}
		<GtfsUploadPanel
			accept={gtfsProfile?.accept ?? '.zip'}
			maxSizeBytes={gtfsProfile?.max_size_bytes}
			{hasServiceDate}
			{uploading}
			error={uploadError}
			onselect={onAddFile}
			onreject={(reason) => (uploadError = reason)}
		/>
	{:else}
		<GtfsDiscoveryPanel
			{provider}
			{candidates}
			rejectedCount={verifiedDiscovery?.rejected_count ?? 0}
			rejectionReasons={verifiedDiscovery?.rejection_reasons ?? {}}
			{addedFeedIds}
			{pendingCandidateIds}
			{hasServiceDate}
			regionPreviewable={previewable(region)}
			hasBbox={!!bbox}
			regionPending={regionPreview.isPending}
			queryPending={verifying}
			queryError={verifyError}
			hasSearched={!!verifiedDiscovery}
			{addError}
			onproviderchange={(next) => (provider = next)}
			onsearch={runVerifiedDiscovery}
			onadd={onAddCandidate}
		/>
	{/if}

	<GtfsFeedList
		{feeds}
		{preflights}
		{pendingKeys}
		{feedKey}
		onremove={removeFeed}
		onmeta={setMeta}
	/>
</div>
