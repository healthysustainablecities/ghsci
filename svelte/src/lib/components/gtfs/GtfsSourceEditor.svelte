<script lang="ts">
	import { uploadFile } from '$lib/api/uploads';
	import { uploadProfilesQuery } from '$lib/api/queries';
	import { regionPreviewQuery, type RegionInput } from '$lib/api/queries';
	import {
		discoverVerifiedGtfs,
		preflightGtfs,
		type GtfsPreflightResponse,
		type GtfsProvider,
		type GtfsVerifiedCandidate,
		type GtfsVerifiedDiscoveryResponse
	} from '$lib/api/gtfs';
	import { projectStore, type GtfsMetadata, type GtfsSource } from '$lib/stores/project.svelte';
	import GtfsDiscoveryPanel from './GtfsDiscoveryPanel.svelte';
	import GtfsFeedList from './GtfsFeedList.svelte';
	import GtfsServiceDateControl from './GtfsServiceDateControl.svelte';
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
	let pendingKeys = $state<Set<string>>(new Set());
	let pendingCandidateIds = $state<Set<string>>(new Set());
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

	function feedKey(feed: GtfsSource): string {
		const params = feed.params;
		const source = params.source_path
			? { source_path: params.source_path }
			: params.fetch
				? { fetch: params.fetch }
				: { title: feed.metadata.title };
		return JSON.stringify({
			source,
			representative_date: params.representative_date ?? serviceDate,
			bbox: bbox ?? null,
			time_window: params.time_window ?? 'weekday_am_peak',
			route_types: params.route_types ?? null,
			agency_ids: params.agency_ids ?? null,
			interpolate_stop_times: params.interpolate_stop_times ?? false
		});
	}

	function setPending(key: string, pending: boolean): void {
		const next = new Set(pendingKeys);
		if (pending) next.add(key);
		else next.delete(key);
		pendingKeys = next;
	}

	function setCandidatePending(id: string, pending: boolean): void {
		const next = new Set(pendingCandidateIds);
		if (pending) next.add(id);
		else next.delete(id);
		pendingCandidateIds = next;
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
				time_window: feed.params.time_window ?? 'weekday_am_peak',
				route_types: feed.params.route_types ?? null,
				agency_ids: feed.params.agency_ids ?? null,
				interpolate_stop_times: feed.params.interpolate_stop_times ?? false,
				...(bbox ? { bbox } : {})
			});
			if (requestSequences[key] === sequence) {
				preflights = { ...preflights, [key]: result };
			}
			return result;
		} finally {
			if (requestSequences[key] === sequence) {
				setPending(key, false);
			}
		}
	}

	async function runPreflightAndAllow(feed: GtfsSource): Promise<boolean> {
		try {
			const result = await runPreflight(feed);
			if (result.status === 'error') {
				addError = result.errors[0] ?? 'This GTFS feed cannot be used for the selected date.';
				return false;
			}
			addError = null;
			return true;
		} catch (e) {
			addError = e instanceof Error ? e.message : 'GTFS preflight failed.';
			return false;
		}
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
				params: { source_path: r.path, representative_date: serviceDate },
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
				representative_date: serviceDate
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
			preflights = { ...preflights, [feedKey(feed)]: c.preflight };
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
				time_window: 'weekday_am_peak',
				country_code: region?.country_code ?? null,
				route_types: null,
				agency_ids: null,
				interpolate_stop_times: false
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

	function setRepDate(iso: string): void {
		serviceDate = iso;
		const next = feeds.map((f) => withDate(f, iso));
		writeFeeds(next);
		if (/^\d{8}$/.test(iso)) {
			for (const feed of next) void runPreflight(feed);
		}
	}

	function previewable(r: RegionInput | null | undefined): boolean {
		if (!r) return false;
		if (r.kind === 'bounds') return Array.isArray(r.bbox) && r.bbox.length === 4;
		if (r.kind === 'place') return !!r.query;
		if (r.kind === 'wkt') return !!r.wkt;
		if (r.kind === 'geojson') return !!r.geojson;
		if (r.kind === 'file') return !!r.path;
		return false;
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

	{#if mode === 'upload'}
		<GtfsUploadPanel
			accept={gtfsProfile?.accept ?? '.zip'}
			maxSizeBytes={gtfsProfile?.max_size_bytes}
			hasServiceDate={hasServiceDate}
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
			addError={addError}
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
