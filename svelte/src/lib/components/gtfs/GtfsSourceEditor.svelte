<script lang="ts">
	import { uploadFile } from '#lib/api/uploads.js';
	import { uploadProfilesQuery } from '#lib/api/queries.js';
	import { regionPreviewQuery, type RegionInput } from '#lib/api/queries.js';
	import { regionPreviewable as previewable } from '#lib/region/previewable.js';
	import {
		defaultTimeWindow,
		discoverVerifiedGtfs,
		preflightGtfs,
		type GtfsPreflightResponse,
		type GtfsProvider,
		type GtfsPreflightRequest,
		type TimeWindow,
		type GtfsVerifiedCandidate,
		type GtfsVerifiedDiscoveryResponse
	} from '#lib/api/gtfs.js';
	import { projectStore, type GtfsMetadata, type GtfsSource } from '#lib/stores/project.svelte.js';
	import { SvelteSet } from 'svelte/reactivity';
	import GtfsDiscoveryPanel from './GtfsDiscoveryPanel.svelte';
	import GtfsFeedList from './GtfsFeedList.svelte';
	import GtfsServiceDateControl from './GtfsServiceDateControl.svelte';
	import GtfsAnalysisWindowControl from './GtfsAnalysisWindowControl.svelte';
	import GtfsSourceModeControl from './GtfsSourceModeControl.svelte';
	import GtfsUploadPanel from './GtfsUploadPanel.svelte';
	import { settingsHref } from '#lib/nav/paths.js';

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
	let searchAbort = $state<AbortController | null>(null);
	// Seconds the current search has been running. The server verifies candidates
	// in one shot, so there is no per-candidate progress to stream without a new
	// endpoint — but a number that moves is the difference between "working" and
	// "frozen", which is what a bare spinner could not say for 20+ seconds.
	let searchElapsed = $state(0);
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
			// Falls back to what the control DISPLAYS, not to a second copy of the
			// backend default: before the first feed exists there is no
			// `params.time_window` to read, and hardcoding the default here sent
			// every discovery out under `weekday_am_peak` no matter what the window
			// picker said.
			// Draft-loose → endpoint-strict boundary (same pattern as the region
			// preview): the store's draft fields are plain strings while the
			// endpoints take literal unions (TCQSM buckets, GTFS weekday names);
			// the pickers only produce members, and the server validates for real.
			time_window: (params?.time_window ?? timeWindow) as TimeWindow,
			date_range: params?.date_range ?? null,
			service_days: (params?.service_days ?? null) as GtfsPreflightRequest['service_days'],
			route_types: (params?.route_types ?? null) as GtfsPreflightRequest['route_types'],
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
		// The key this search is FOR, captured BEFORE the await. Read after it (as
		// `lastSearchKey = discoveryKey` used to), it is whatever the controls hold
		// when the response LANDS — so switching provider mid-flight stamped one
		// provider's feeds with the other provider's key, and the invalidation
		// effect below then saw a match and left them on screen as current.
		const searchKey = discoveryKey;
		// The server downloads and preflights every candidate, which measured 6.5s
		// for Valencia's ten and can run far longer on a slow link. That is too long
		// to hold someone captive, so the search is abandonable.
		const controller = new AbortController();
		searchAbort = controller;
		verifying = true;
		verifyError = null;
		addError = null;
		searchElapsed = 0;
		const ticker = setInterval(() => (searchElapsed += 1), 1000);
		try {
			const result = await discoverVerifiedGtfs(
				{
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
				},
				controller.signal
			);
			// Superseded: the user moved a control while this was in flight, so these
			// feeds answer a question no longer on screen. Drop them — the panel is
			// already empty (the invalidation effect cleared it) and showing a stale
			// list is worse than showing none.
			if (discoveryKey !== searchKey) return;
			verifiedDiscovery = result;
			lastSearchKey = searchKey;
		} catch (e) {
			// Same for the failure: an error about the previous provider, sitting
			// under the new one, reads as the new one failing.
			if (discoveryKey !== searchKey) return;
			// A cancel is not a failure — the user already knows, and an alert
			// reporting their own click back to them is noise.
			if (controller.signal.aborted) return;
			verifyError = e instanceof Error ? e.message : 'Verified GTFS search failed.';
		} finally {
			clearInterval(ticker);
			if (searchAbort === controller) searchAbort = null;
			verifying = false;
		}
	}

	function cancelDiscovery(): void {
		searchAbort?.abort();
	}

	// Unmounting mid-search leaves the request running and the ticker firing at a
	// component that is gone; aborting settles the promise, which runs the
	// `finally` that clears both.
	$effect(() => () => searchAbort?.abort());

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
		// it is a valid config (the backend applies the methodology's window) but readiness
		// then reports "needs attention" for a feed whose window the UI is showing right
		// next to the warning — so write what we display.
		if (!first) return { time_window: timeWindow };
		return Object.fromEntries(
			APPLY_WINDOW_KNOBS.filter((k) => first[k] !== undefined).map((k) => [k, first[k]])
		);
	}

	// The window chosen BEFORE any feed exists. The control used to be hidden until
	// `feeds.length > 0`, which was backwards: discovery verifies every candidate
	// against this window, so the one search where it cannot be seen is the one
	// where it decides the results. Shown always — and with no feed to write it
	// into yet, it parks here until `inheritedWindowParams()` puts it on the first.
	let pendingWindow = $state<TimeWindow | undefined>(undefined);
	// With none chosen, the methodology's own window (legacy GHSCI: 07:00–19:00), the one
	// the backend measures a feed with no window in, so what is shown is what runs.
	const timeWindow = $derived(
		feeds[0]?.params.time_window ??
			pendingWindow ??
			defaultTimeWindow(projectStore.config.methodology)
	);

	function setTimeWindow(next: TimeWindow): void {
		pendingWindow = next;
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
	// What a displayed result set is an answer TO. Every field `runVerifiedDiscovery`
	// puts in the request body belongs here, the window knobs included: candidates
	// are VERIFIED against those knobs, so leaving them out kept a list of feeds on
	// screen that had been proven usable for the previous analysis window.
	//
	// Spread LAST and from the same helper the request uses, so the two cannot drift
	// and the key's byte order stays stable.
	const discoveryKey = $derived(
		JSON.stringify({
			provider,
			bbox: bbox ?? null,
			representative_date: serviceDate,
			country_code: region?.country_code ?? null,
			...endpointWindowParams(feeds[0]?.params)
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

<!--
	Order: WHAT is being measured, then WHERE the data comes from.

	The mode select used to sit first and the analysis window last (and hidden
	until a feed existed), which split the two questions across the panel and put
	`Source` — the mode — three controls above `Feed source` — the provider. Two
	near-identical labels, far enough apart to read as unrelated, is what made the
	interaction unreadable. Date and window are now one block, source and provider
	the next, and neither pair shares a word with the other.
-->
<div class="space-y-6">
	<GtfsServiceDateControl
		value={serviceDate}
		error={addError && !hasServiceDate ? addError : null}
		onchange={setRepDate}
	/>

	<GtfsAnalysisWindowControl value={timeWindow as TimeWindow} onchange={setTimeWindow} />

	<GtfsSourceModeControl value={mode} onchange={(next) => (mode = next)} />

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
			regionHref={settingsHref(projectStore.id, 'region')}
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
			queryElapsed={searchElapsed}
			queryError={verifyError}
			oncancel={cancelDiscovery}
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
