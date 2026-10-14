<script lang="ts">
	// One catalogue timetable in the list. It fills in from its own quick check
	// (range reads of the zip): the modes, how many of its stops are in the area,
	// the dates it runs and its size. A row that cannot be checked says so and
	// leaves the others alone.
	import Plus from '@lucide/svelte/icons/plus';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Spinner } from '#lib/components/ui/spinner/index.js';
	import {
		daysUntil,
		formatGtfsDate,
		formatSpan,
		modeList,
		type Candidate,
		type QuickCheck
	} from '#lib/api/gtfs.js';
	import { formatBytes, formatNumber } from '#lib/utils.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		candidate,
		check,
		sameAs = null,
		added = false,
		onadd,
		older = null,
		onaddolder = () => {},
		onpoint
	}: {
		candidate: Candidate;
		check: {
			data?: QuickCheck;
			isPending: boolean;
			isError: boolean;
			/** Its server sends the file whole: it is checked once added. */
			onAdd?: boolean;
			refetch: () => unknown;
		};
		sameAs?: string | null;
		added?: boolean;
		onadd: () => void;
		/** The year of an earlier copy to offer, when the latest misses the study year. */
		older?: number | null;
		onaddolder?: () => void;
		onpoint: () => void;
	} = $props();

	const facts = $derived(check.data);
	const end = $derived(facts?.service?.end ?? null);
	const left = $derived(end ? daysUntil(end) : null);
	const empty = $derived(facts?.stops_in_area === 0);
	const summary = $derived(
		facts
			? [
					facts.modes?.length ? modeList(facts.modes) : null,
					facts.stops_in_area == null
						? null
						: facts.stops_in_area === 0
							? m.gtfs_no_stops_in_area()
							: m.gtfs_stops_in_area({
									count: facts.stops_in_area,
									shown: formatNumber(facts.stops_in_area)
								}),
					facts.service ? formatSpan(facts.service.start, facts.service.end) : null,
					formatBytes(facts.size_bytes)
				]
					.filter(Boolean)
					.join(' · ')
			: ''
	);
</script>

<li class="flex flex-wrap items-center gap-3 px-4 py-3" onmouseenter={onpoint} onfocusin={onpoint}>
	<div class="min-w-0 flex-[1_1_18rem]">
		<div class="flex flex-wrap items-center gap-2">
			<span class={['font-medium', empty && 'text-muted-foreground']}>{candidate.operator}</span>
			{#if candidate.official}
				<Badge variant="outline">{m.gtfs_official()}</Badge>
			{/if}
			{#if left != null && left < 0}
				<Badge variant="secondary">{m.gtfs_ended({ date: formatGtfsDate(end as string) })}</Badge>
			{:else if left != null && left <= 30}
				<Badge variant="attention">{m.gtfs_ends_in({ days: left })}</Badge>
			{/if}
			{#if sameAs}
				<Badge variant="secondary">{m.gtfs_same_network({ name: sameAs })}</Badge>
			{/if}
		</div>
		{#if !candidate.downloadable}
			<p class="text-muted-foreground mt-0.5 text-sm">{m.gtfs_cannot_download()}</p>
		{:else if check.isPending}
			<p class="text-muted-foreground mt-0.5 flex items-center gap-1.5 text-sm">
				<Spinner class="size-3.5" aria-hidden="true" />{m.gtfs_checking_stops()}
			</p>
		{:else if check.onAdd}
			<p class="text-muted-foreground mt-0.5 text-sm">{m.gtfs_checked_on_add()}</p>
		{:else if check.isError}
			<p class="text-destructive mt-0.5 flex flex-wrap items-center gap-2 text-sm">
				{m.gtfs_check_failed()}
				<Button variant="link" size="xs" class="h-auto p-0" onclick={() => check.refetch()}>
					{m.gtfs_try_again()}
				</Button>
			</p>
		{:else}
			<p class="text-muted-foreground mt-0.5 text-sm tabular-nums">{summary}</p>
		{/if}
	</div>
	{#if older != null && !added}
		<Button variant="outline" size="sm" onclick={onaddolder}>
			{m.gtfs_use_year_copy({ year: String(older) })}
		</Button>
	{/if}
	<Button
		variant="outline"
		size="sm"
		disabled={added || !candidate.downloadable}
		aria-label={added ? undefined : m.gtfs_add_named({ name: candidate.operator })}
		onclick={onadd}
	>
		{#if added}{m.gtfs_added()}{:else}<Plus aria-hidden="true" />{m.gtfs_add()}{/if}
	</Button>
</li>
