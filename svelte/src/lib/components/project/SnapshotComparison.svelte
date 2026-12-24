<script lang="ts">
	// How the city changed between two of its snapshots. The older is computed again
	// on the terms of the newer, so what the data or the method did is told apart from
	// the rest.
	import { browser } from '$app/env';
	import { createQuery, useQueryClient } from '@tanstack/svelte-query';
	import { api } from '#lib/api/client.js';
	import { catalogMetricsQuery } from '#lib/api/metrics.js';
	import { queryKeys } from '#lib/api/queryKeys.js';
	import type { components } from '#lib/api/schema.js';
	import { problemMessage, settled, throwApiProblem } from '#lib/api/submit.js';
	import {
		areaNames,
		changeCsv,
		changeSections,
		type ChangeRow
	} from '#lib/components/compare/snapshotChange.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import { InlineMessage } from '#lib/components/ui/inline-message/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import * as m from '#lib/paraglide/messages.js';
	import { formatDate, formatDateTime, formatHeadline, formatNumber } from '#lib/utils.js';

	const PATH = '/api/v1/projects/{project_id}/city-snapshots/{older_id}/compared-with/{newer_id}';

	let {
		projectId,
		snapshots
	}: { projectId: string; snapshots: components['schemas']['CitySnapshot'][] } = $props();

	const client = useQueryClient();
	const byDate = $derived([...snapshots].sort((a, b) => a.results_at.localeCompare(b.results_at)));
	let from = $state('');
	let to = $state('');
	const kept = (id: string) => byDate.find((snapshot) => snapshot.id === id);
	const older = $derived(kept(from) ?? byDate[0]);
	const newer = $derived(kept(to) ?? byDate[byDate.length - 1]);
	const pair = $derived({
		project_id: projectId,
		older_id: older?.id ?? '',
		newer_id: newer?.id ?? ''
	});
	const distinct = $derived(pair.older_id !== pair.newer_id);

	const comparison = createQuery(() => ({
		queryKey: queryKeys.cityComparison(projectId, pair.older_id, pair.newer_id),
		enabled: browser && distinct,
		queryFn: async () => {
			// No answer is an answer: never compared.
			const { data, error, response } = await api.GET(PATH, { params: { path: pair } });
			if (error) throwApiProblem(error, response);
			return data ?? null;
		},
		refetchInterval: (query) => (query.state.data?.status === 'running' ? 3000 : false)
	}));
	const catalog = catalogMetricsQuery();

	const result = $derived(comparison.data);
	const terms = $derived(result?.terms);
	const figures = $derived(result?.figures ?? []);
	const metrics = $derived(
		(catalog.data?.items ?? []).filter((metric) => metric.default_display !== 'hidden')
	);
	// What neither date has says nothing.
	const mapped = $derived((result?.osm ?? []).filter((row) => row.older || row.newer));
	const areas = $derived(areaNames(figures));
	let chosenArea = $state('');
	const area = $derived(areas.includes(chosenArea) ? chosenArea : null);
	const sections = $derived(changeSections(metrics, figures, area));

	const broken = {
		population: m.compare_snapshots_broken_population,
		vegetation: m.compare_snapshots_broken_vegetation,
		heat: m.compare_snapshots_broken_heat
	};
	const notes = $derived.by(() => {
		if (!terms) return [];
		const lines = terms.broken.map((kind) => broken[kind]());
		const [then, now] = terms.population_years;
		if (terms.population !== 'break') {
			if (terms.population === 'newer_release') lines.push(m.compare_snapshots_newer_release());
			if (then && then === now) lines.push(m.compare_snapshots_same_year({ year: then }));
		}
		if (terms.population_projected) lines.push(m.compare_snapshots_projected());
		if (terms.shared_area_pct < 100)
			lines.push(
				m.compare_snapshots_shared_area({
					share: formatNumber(terms.shared_area_pct, { maximumFractionDigits: 1 })
				})
			);
		if (terms.settings.length)
			lines.push(
				m.compare_snapshots_settings({
					newer: newer.label,
					settings: terms.settings.map((name) => name.replaceAll('_', ' ')).join(', ')
				})
			);
		if (terms.newer_recomputed) lines.push(m.compare_snapshots_recomputed({ newer: newer.label }));
		// Empty: one extract. (Null: not said.)
		lines.push(
			result?.osm?.length === 0 ? m.compare_snapshots_osm_same() : m.compare_snapshots_osm()
		);
		return lines;
	});

	let asking = $state(false);
	let failure = $state<{ title: string; description: string } | null>(null);

	async function ask(method: 'POST' | 'DELETE') {
		const path = { ...pair };
		failure = null;
		asking = true;
		const { error } = await settled(
			method === 'POST'
				? api.POST(PATH, { params: { path } })
				: api.DELETE(PATH, { params: { path } })
		);
		if (error)
			failure = {
				title:
					method === 'POST'
						? m.compare_snapshots_start_failed()
						: m.compare_snapshots_stop_failed(),
				description: problemMessage(error, '')
			};
		await client.invalidateQueries({
			queryKey: queryKeys.cityComparison(path.project_id, path.older_id, path.newer_id)
		});
		asking = false;
	}

	const shown = (row: ChangeRow, value: number | null) =>
		value === null
			? '—'
			: `${formatHeadline(value, row.unit)}${row.unit.startsWith('%') ? '%' : ''}`;
	/** A difference, signed; of percentages, in points. */
	const signed = (row: ChangeRow, value: number | null) => {
		if (value === null) return '—';
		const text = formatHeadline(Math.abs(value), row.unit);
		const sign = !/[1-9]/.test(text) ? '' : value > 0 ? '+' : '−';
		return `${sign}${text}${row.unit.startsWith('%') ? ` ${m.compare_snapshots_points()}` : ''}`;
	};

	type Mapped = (typeof mapped)[number];
	const mappedNames: Record<string, () => string> = {
		streets: m.compare_snapshots_osm_streets,
		open_space: m.compare_snapshots_osm_open_space
	};
	const mappedName = (row: Mapped) => row.label ?? mappedNames[row.layer]?.() ?? row.layer;
	const amount = (row: Mapped, value: number) => {
		const digits = row.unit === 'count' ? 0 : 1;
		return formatNumber(value, { minimumFractionDigits: digits, maximumFractionDigits: digits });
	};
	const part = (row: Mapped, value: number, sign: string) => {
		const text = amount(row, value);
		return /[1-9]/.test(text) ? sign + text : text;
	};

	function exportCsv() {
		const link = document.createElement('a');
		link.href = URL.createObjectURL(new Blob([changeCsv(metrics, figures)], { type: 'text/csv' }));
		link.download = 'snapshot-comparison.csv';
		link.click();
		URL.revokeObjectURL(link.href);
	}
</script>

<section class="space-y-4 border-t pt-4" aria-labelledby="compare-snapshots-title">
	<div>
		<h3 id="compare-snapshots-title" class="text-sm font-semibold">
			{m.compare_snapshots_title()}
		</h3>
		<p class="text-muted-foreground text-sm">{m.compare_snapshots_description()}</p>
	</div>

	<div class="flex flex-wrap items-end gap-3">
		<div class="space-y-2">
			<Label for="compare-from">{m.compare_snapshots_from()}</Label>
			<Select id="compare-from" bind:value={() => pair.older_id, (id) => (from = id)}>
				{#each byDate as snapshot (snapshot.id)}
					<option value={snapshot.id}>{snapshot.label}</option>
				{/each}
			</Select>
		</div>
		<div class="space-y-2">
			<Label for="compare-to">{m.compare_snapshots_to()}</Label>
			<Select id="compare-to" bind:value={() => pair.newer_id, (id) => (to = id)}>
				{#each byDate as snapshot (snapshot.id)}
					<option value={snapshot.id}>{snapshot.label}</option>
				{/each}
			</Select>
		</div>
		{#if result?.status === 'running'}
			<Button variant="outline" disabled={asking} onclick={() => ask('DELETE')}>
				{m.compare_snapshots_stop()}
			</Button>
		{:else}
			<Button disabled={asking || !distinct || comparison.isPending} onclick={() => ask('POST')}>
				{result?.status === 'succeeded' ? m.compare_snapshots_again() : m.compare_snapshots_start()}
			</Button>
		{/if}
		{#if figures.length}
			<Button variant="outline" disabled={!sections.length} onclick={exportCsv}>
				{m.compare_snapshots_export()}
			</Button>
		{/if}
	</div>

	{#if failure}
		<InlineMessage variant="error" title={failure.title} description={failure.description} />
	{/if}

	<div aria-live="polite" class="text-muted-foreground space-y-2 text-sm">
		{#if comparison.isError}
			<InlineMessage
				variant="error"
				title={m.compare_snapshots_load_failed()}
				description={problemMessage(comparison.error, '')}
			/>
		{:else if result?.status === 'running'}
			<p>{m.compare_snapshots_running({ started: formatDateTime(result.started_at) })}</p>
		{:else if result?.status === 'failed'}
			<InlineMessage
				variant="error"
				title={m.compare_snapshots_failed()}
				description={result.error ?? ''}
			/>
		{:else if result?.status === 'succeeded'}
			<p>
				{m.compare_snapshots_done({
					date: formatDate(result.finished_at ?? result.started_at),
					version: (result.code_versions ?? []).join(', ')
				})}
			</p>
			<ul class="list-disc space-y-1 pl-5">
				{#each notes as note (note)}
					<li>{note}</li>
				{/each}
			</ul>
		{/if}
	</div>

	{#if result?.status === 'succeeded' && sections.length + areas.length > 0}
		{#if areas.length}
			<div class="space-y-2">
				<Label for="compare-area">{m.compare_snapshots_area()}</Label>
				<Select id="compare-area" bind:value={chosenArea}>
					<option value="">{m.compare_snapshots_whole_city()}</option>
					{#each areas as name (name)}
						<option value={name}>{name}</option>
					{/each}
				</Select>
			</div>
		{/if}
		<!-- svelte-ignore a11y_no_noninteractive_tabindex (a scroll area needs the keyboard) -->
		<div
			class="overflow-x-auto rounded-lg border"
			role="region"
			tabindex="0"
			aria-labelledby="compare-snapshots-title"
		>
			<table class="w-full text-sm" aria-labelledby="compare-snapshots-title">
				<thead class="text-xs">
					<tr>
						<th scope="col" class="px-3 py-2 text-left font-medium">
							{m.compare_snapshots_measure()}
						</th>
						<th scope="col" class="px-3 py-2 text-right font-medium">
							{m.compare_snapshots_published({ label: older.label })}
						</th>
						<th scope="col" class="px-3 py-2 text-right font-medium">
							{m.compare_snapshots_revised({ label: older.label })}
						</th>
						<th scope="col" class="px-3 py-2 text-right font-medium">{newer.label}</th>
						<th scope="col" class="px-3 py-2 text-right font-medium">
							{m.compare_snapshots_revision()}
						</th>
						<th scope="col" class="px-3 py-2 text-right font-medium">
							{m.compare_snapshots_change()}
						</th>
					</tr>
				</thead>
				{#each sections as section (section.topic)}
					<tbody>
						<tr class="bg-muted/40 border-t">
							<th scope="colgroup" colspan="6" class="px-3 py-2 text-left text-xs font-semibold">
								{section.label}
							</th>
						</tr>
						{#each section.rows as row (row.key)}
							<tr class="border-t tabular-nums">
								<th scope="row" class="px-3 py-2 text-left font-normal">
									{row.label}
									<span class="text-muted-foreground block text-xs">{row.unit}</span>
								</th>
								<td class="px-3 py-2 text-right">{shown(row, row.figure.older_published)}</td>
								<td class="px-3 py-2 text-right">{shown(row, row.figure.older)}</td>
								<td class="px-3 py-2 text-right">{shown(row, row.figure.newer)}</td>
								<td class="text-muted-foreground px-3 py-2 text-right">
									{signed(row, row.figure.revision)}
								</td>
								<td class="px-3 py-2 text-right">
									{#if row.figure.broken}
										<span class="text-muted-foreground">{m.compare_snapshots_break()}</span>
									{:else}
										<span class={row.figure.within_revision ? '' : 'font-semibold'}>
											{signed(row, row.figure.change)}
										</span>
										{#if row.figure.within_revision}
											<span class="text-muted-foreground block text-xs">
												{m.compare_snapshots_within_revision()}
											</span>
										{/if}
									{/if}
								</td>
							</tr>
						{/each}
					</tbody>
				{/each}
			</table>
		</div>

		{#if mapped.length}
			<div>
				<h4 id="compare-osm-title" class="text-sm font-semibold">
					{m.compare_snapshots_osm_title()}
				</h4>
				<p class="text-muted-foreground text-sm">{m.compare_snapshots_osm_description()}</p>
			</div>
			<!-- svelte-ignore a11y_no_noninteractive_tabindex (a scroll area needs the keyboard) -->
			<div
				class="overflow-x-auto rounded-lg border"
				role="region"
				tabindex="0"
				aria-labelledby="compare-osm-title"
			>
				<table class="w-full text-sm" aria-labelledby="compare-osm-title">
					<thead class="text-xs">
						<tr>
							<th scope="col" class="px-3 py-2 text-left font-medium">
								{m.compare_snapshots_osm_mapped()}
							</th>
							{#each [older.label, m.compare_snapshots_osm_added(), m.compare_snapshots_osm_removed(), m.compare_snapshots_osm_redrawn(), newer.label] as heading, column (column)}
								<th scope="col" class="px-3 py-2 text-right font-medium">{heading}</th>
							{/each}
						</tr>
					</thead>
					<tbody>
						{#each mapped as row (row.layer)}
							<tr class="border-t tabular-nums">
								<th scope="row" class="px-3 py-2 text-left font-normal">
									{mappedName(row)}
									{#if row.unit !== 'count'}
										<span class="text-muted-foreground block text-xs">{row.unit}</span>
									{/if}
								</th>
								<td class="px-3 py-2 text-right">{amount(row, row.older)}</td>
								<td class="px-3 py-2 text-right">{part(row, row.added, '+')}</td>
								<td class="px-3 py-2 text-right">{part(row, row.removed, '−')}</td>
								<td class="text-muted-foreground px-3 py-2 text-right">
									{row.redrawn === null ? '—' : amount(row, row.redrawn)}
								</td>
								<td class="px-3 py-2 text-right">{amount(row, row.newer)}</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}
	{/if}
</section>
