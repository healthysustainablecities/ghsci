<script lang="ts">
	// An access card's method: Published (the stored city figure) or Explore (the
	// reader's own threshold, scoring, statistic and unit). Every figure is the
	// access view endpoint's; the server scores, weights and decides whether a
	// request is the published method, so nothing here computes or claims one.
	// The threshold also recolours the map (`onThreshold`), where a tile pixel is
	// one grid cell.
	import { fetchAccessView, type AccessView, type AccessViewQuery } from '#lib/api/access.js';
	import { latestOnly } from '#lib/analysis/accessView.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Segmented } from '#lib/components/ui/segmented/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { Skeleton } from '#lib/components/ui/skeleton/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatHeadline, formatNumber } from '#lib/utils.js';

	let {
		projectId,
		accessKey,
		basisNote = null,
		thresholdApplied = false,
		onThreshold
	}: {
		projectId: string;
		/** The destination (`bar`, `pt_any`, ...). */
		accessKey: string;
		/** How the whole-city figure is formed, for this project's methodology. */
		basisNote?: string | null;
		/** The map paints the threshold now. */
		thresholdApplied?: boolean;
		/** The threshold to paint the map at; null: the classes. */
		onThreshold: (thresholdM: number | null) => void;
	} = $props();

	const metres = (value: number) => formatNumber(Math.round(value));

	type Mode = 'published' | 'explore';
	type Scoring = NonNullable<AccessViewQuery['scoring']>;
	type Statistic = NonNullable<AccessViewQuery['statistic']>;
	type Answer = { query: AccessViewQuery; view: AccessView | null };

	let mode = $state<Mode>('published');
	let threshold = $state<number | null>(null);
	let scoring = $state<Scoring | null>(null);
	let statistic = $state<Statistic>('share_within');
	let unit = $state('region');
	let answer = $state<Answer | null>(null);
	// The last view that came back: the controls are drawn from it, so a request
	// that answers "not computed" (409) leaves the way back to the published one.
	let lastView = $state<AccessView | null>(null);
	let failed = $state(false);
	let loading = $state(true);

	const query = $derived<AccessViewQuery>(
		mode === 'published'
			? { unit: 'region' }
			: {
					unit,
					statistic,
					...(threshold != null && { threshold_m: threshold }),
					...(scoring && { scoring })
				}
	);

	const loader = latestOnly(
		(q: AccessViewQuery, signal: AbortSignal) =>
			fetchAccessView(projectId, accessKey, q, signal).then((view) => ({ query: q, view })),
		(result) => {
			loading = false;
			failed = 'error' in result;
			if ('ok' in result) {
				answer = result.ok;
				if (result.ok.view) lastView = result.ok.view;
			}
		}
	);
	$effect(() => {
		loading = true;
		loader.request($state.snapshot(query));
	});
	$effect(() => () => loader.dispose());

	const view = $derived(lastView);
	/** The latest answer's figures; null when it was "not computed". */
	const figures = $derived(answer?.view ?? null);
	// The controls start at the published method.
	$effect(() => {
		if (!view || threshold != null) return;
		threshold = view.published.threshold_m;
		scoring = view.published.scoring;
	});
	$effect(() => onThreshold(mode === 'explore' ? threshold : null));
	$effect(() => () => onThreshold(null));

	const shownStatistic = $derived(answer?.query.statistic ?? 'share_within');
	const format = (value: number | null) => {
		if (shownStatistic === 'median_distance')
			return value == null
				? m.access_view_beyond_horizon({ distance: metres(view?.horizon_m ?? 0) })
				: `${metres(value)} m`;
		return value == null ? '—' : `${formatHeadline(value, '%')} %`;
	};
	const unitOptions = $derived([
		{ value: 'region', label: m.access_view_unit_city() },
		...(view?.area_files ?? []).map((file) => ({
			value: `area:${file.source_id}`,
			label: file.name ?? m.access_view_unit_areas()
		}))
	]);
</script>

<div class="space-y-2 border-t pt-2 text-xs" data-testid="access-explore">
	{#if !answer && !failed}
		<Skeleton class="h-16 w-full" />
	{:else if failed && !answer}
		<p class="text-destructive">{m.access_view_failed()}</p>
	{:else if !view}
		<p class="text-muted-foreground">{m.access_view_not_computed()}</p>
	{:else}
		{#if view.views_available}
			<Segmented
				label={m.access_view_method()}
				value={mode}
				onValueChange={(value) => (mode = value)}
				options={[
					{ value: 'published', label: m.access_view_method_published() },
					{ value: 'explore', label: m.access_view_method_explore() }
				]}
			/>
		{:else}
			<p class="text-muted-foreground">{view.reason}</p>
		{/if}

		{#if mode === 'explore' && view.views_available && threshold != null}
			<div class="space-y-2">
				<span id="access-threshold" class="block">
					{m.access_view_threshold({ distance: metres(threshold) })}
				</span>
				<Slider
					value={threshold}
					min={50}
					max={view.horizon_m}
					step={50}
					ariaLabel={m.access_view_threshold({ distance: metres(threshold) })}
					onValueChange={(value) => (threshold = value)}
				/>
				{#if !thresholdApplied}
					<p class="text-muted-foreground">{m.access_view_zoom_in()}</p>
				{/if}
				<label class="block space-y-1">
					<span>{m.access_view_scoring()}</span>
					<Select
						value={scoring ?? 'binary'}
						onvalue={(value) => (scoring = value)}
						options={[
							{ value: 'binary', label: m.access_view_scoring_binary() },
							{ value: 'soft_threshold', label: m.access_view_scoring_soft() }
						] as const}
					/>
				</label>
				<label class="block space-y-1">
					<span>{m.access_view_statistic()}</span>
					<Select
						value={statistic}
						onvalue={(value) => (statistic = value)}
						options={[
							{ value: 'share_within', label: m.access_view_statistic_share() },
							{ value: 'median_distance', label: m.access_view_statistic_median() }
						] as const}
					/>
				</label>
				{#if unitOptions.length > 1}
					<label class="block space-y-1">
						<span>{m.access_view_unit()}</span>
						<Select value={unit} onvalue={(value) => (unit = value)} options={unitOptions} />
					</label>
				{/if}
			</div>
		{:else}
			<p class="text-muted-foreground">
				{m.access_view_published_method({
					distance: metres(view.published.threshold_m)
				})}
			</p>
		{/if}

		<div class="flex items-center gap-2">
			{#if figures?.exploratory}
				<Badge variant="outline">{m.access_view_exploratory()}</Badge>
			{/if}
			{#if loading}
				<Spinner class="size-3" aria-hidden="true" />
			{/if}
			{#if failed}
				<span class="text-destructive">{m.access_view_failed()}</span>
			{/if}
		</div>
		{#if !figures}
			<p class="text-muted-foreground">{m.access_view_not_computed()}</p>
		{/if}
		<ul class="max-h-40 space-y-0.5 overflow-auto" aria-busy={loading}>
			{#each figures?.groups ?? [] as group (group.feature_id)}
				<li class="flex justify-between gap-2">
					<span class="truncate">{group.name ?? m.access_view_unit_city()}</span>
					<span class="font-medium tabular-nums">{format(group.value)}</span>
				</li>
			{/each}
		</ul>
		{#if !figures}
			<!-- no figures, nothing to qualify -->
		{:else if answer?.query.unit === 'region' && basisNote}
			<p class="text-muted-foreground">{basisNote}</p>
		{:else if answer?.query.unit?.startsWith('area:')}
			<p class="text-muted-foreground">{m.access_view_area_note()}</p>
		{/if}
	{/if}
</div>
