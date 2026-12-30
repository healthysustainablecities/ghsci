<script lang="ts">
	// The downloads on the same grouped list as the indicator picker: the report,
	// then the indicators under the same topic headings, then the map layers and the
	// legacy tables. A plain list: each row's tick, links and buttons are its own
	// controls, reached with Tab; the format and the button stay pinned
	// underneath. What is ticked lives in `createDownloads`.
	import { Download, FileText } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import HelpHint from '#lib/components/ui/help-hint/HelpHint.svelte';
	import { Segmented } from '#lib/components/ui/segmented/index.js';
	import GroupedList, { type ListGroup } from '#lib/components/ui/grouped-list/GroupedList.svelte';
	import { metricGroups, topicIcon } from '#lib/components/indicators/families.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { createDownloads } from '#lib/analysis/downloads.svelte.js';
	import { formatNumber, languageName } from '#lib/utils.js';
	import * as msg from '#lib/paraglide/messages.js';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();
	// svelte-ignore state_referenced_locally
	const dl = createDownloads(workspace);

	type Metric = AnalysisWorkspace['metrics'][number];
	type Layer = AnalysisWorkspace['layers'][number];
	type Report = AnalysisWorkspace['reports']['items'][number];
	type Row =
		| { kind: 'report'; key: string; report: Report }
		| { kind: 'note'; key: string }
		| { kind: 'metric'; key: string; metric: Metric }
		| { kind: 'layer'; key: string; name: string; layers: Layer[] }
		| { kind: 'legacy'; key: string; table: string };

	const legacyTables: Record<string, string> = $derived({
		indicators_region: msg.download_legacy_region(),
		indicators_grid: msg.download_legacy_grid(),
		indicators_sample_points: msg.download_legacy_points()
	});
	const legacyFormats = [
		['geoparquet', 'GeoParquet'],
		['gpkg', 'GeoPackage']
	];

	// A feature type is one file, whatever the layers drawn from it.
	const fileName = (type: string, layers: Layer[]) =>
		type === 'grid_cell' && layers.some((layer) => layer.id.startsWith('heat_'))
			? msg.download_grid_layers()
			: type === 'landsat_hot_season'
				? msg.download_landsat_layers()
				: layers.map((layer) => layer.name).join(', ');

	const groups = $derived.by<ListGroup<Row>[]>(() => {
		const out: ListGroup<Row>[] = [];
		const reportRows: Row[] = workspace.reports.items.map((report) => ({
			kind: 'report',
			key: report.report_id,
			report
		}));
		if (dl.reportNote) reportRows.push({ kind: 'note', key: 'report-note' });
		if (reportRows.length)
			out.push({ key: 'report', label: msg.download_report(), icon: FileText, items: reportRows });
		for (const { topic, label, groups } of metricGroups(workspace.metrics))
			out.push({
				key: topic,
				label,
				icon: topicIcon(topic),
				items: groups
					.flatMap(({ items }) => items)
					.map((metric) => ({ kind: 'metric', key: metric.key, metric }))
			});
		if (workspace.layers.length)
			out.push({
				key: 'layers',
				label: msg.download_layers(),
				items: [...Map.groupBy(workspace.layers, (layer) => layer.type_slug)].map(
					([key, layers]) => ({ kind: 'layer', key, name: fileName(key, layers), layers })
				)
			});
		if (workspace.metrics.length)
			out.push({
				key: 'legacy',
				label: msg.download_legacy(),
				items: Object.keys(legacyTables).map((table) => ({ kind: 'legacy', key: table, table }))
			});
		return out;
	});

	// The headings are searched too, by the list.
	const keywords = (row: Row): string[] =>
		row.kind === 'report'
			? [languageName(row.report.language), 'PDF']
			: row.kind === 'note'
				? [dl.reportNote?.text ?? '']
				: row.kind === 'metric'
					? [row.metric.shortLabel, row.metric.label, row.metric.summary]
					: row.kind === 'layer'
						? [
								row.name,
								...row.layers.map((layer) => layer.name),
								row.layers[0].render_as === 'raster' ? 'GeoTIFF' : 'GeoJSON'
							]
						: [legacyTables[row.table]];

	function flip(set: Set<string>, key: string): void {
		if (set.has(key)) set.delete(key);
		else set.add(key);
	}

	const linkClass =
		'hover:bg-background text-muted-foreground hover:text-foreground shrink-0 rounded px-1.5 py-0.5 text-xs';
</script>

{#snippet tick(ticked: Set<string>, key: string, name: string, title = name)}
	<label class="flex min-w-0 flex-1 cursor-pointer items-center gap-2">
		<Checkbox
			checked={ticked.has(key)}
			onCheckedChange={() => flip(ticked, key)}
			aria-label={name}
		/>
		<span class="min-w-0 flex-1" {title}>{name}</span>
	</label>
{/snippet}

<GroupedList
	class="h-full"
	label={msg.downloads_label()}
	placeholder={msg.downloads_search()}
	{groups}
	itemKey={(row) => row.key}
	{keywords}
	band={(row) => (row.kind === 'metric' ? row.metric.groupLabel : null)}
>
	{#snippet row(row)}
		{#if row.kind === 'report'}
			{const language = $derived(languageName(row.report.language))}
			<span class="min-w-0 flex-1 truncate">{language}</span>
			<a
				href={row.report.view_url}
				target="_blank"
				rel="noopener"
				aria-label={msg.report_view_label({ language })}
				class={linkClass}
			>
				{msg.report_view()}
			</a>
			<a
				href={row.report.download_url}
				download
				aria-label={msg.report_download_label({ language })}
				class={linkClass}
			>
				{msg.report_download()}
			</a>
		{:else if row.kind === 'note'}
			<span class="text-muted-foreground min-w-0 flex-1 text-2xs">{dl.reportNote?.text}</span>
			{#if dl.reportNote?.action}
				<Button variant="outline" size="sm" onclick={() => workspace.updateReport()}>
					{dl.reportNote.action}
				</Button>
			{/if}
		{:else if row.kind === 'metric'}
			{@render tick(dl.metricKeys, row.key, row.metric.shortLabel, row.metric.label)}
			{#if row.metric.key === workspace.selectedFamilyKey}
				<span class="text-muted-foreground shrink-0 text-xs">{msg.download_on_map()}</span>
			{/if}
		{:else if row.kind === 'layer'}
			{@render tick(dl.layerSlugs, row.key, row.name)}
			<span class="text-muted-foreground shrink-0 text-xs tabular-nums">
				{row.layers[0].render_as === 'raster' ? 'GeoTIFF' : formatNumber(row.layers[0].count)}
			</span>
		{:else}
			<span class="flex min-w-0 flex-1 flex-col">
				<span class="flex min-w-0 items-center gap-1">
					<span class="truncate">{legacyTables[row.table]}</span>
					{#if row.key === 'indicators_region'}
						<HelpHint content={msg.download_legacy_note()} title={msg.download_legacy()} />
					{/if}
				</span>
				{#if dl.legacyErrors.get(row.table)}
					<span class="text-destructive text-2xs" role="alert" data-testid="legacy-error">
						{dl.legacyErrors.get(row.table)}
					</span>
				{/if}
			</span>
			{#each legacyFormats as [fmt, name] (fmt)}
				<a
					href={dl.legacyHref(row.table, fmt)}
					download
					aria-label={msg.download_legacy_label({ table: legacyTables[row.table], format: name })}
					onclick={(event) => {
						event.preventDefault();
						void dl.downloadLegacy(row.table, fmt);
					}}
					class={linkClass}
				>
					{name}
				</a>
			{/each}
		{/if}
	{/snippet}
	{#snippet footer()}
		<div class="flex flex-col gap-2">
			<Segmented
				label={msg.download_format()}
				value={dl.format}
				onValueChange={(v) => (dl.format = v)}
				options={[
					{ value: 'geojson', label: 'GeoJSON' },
					{ value: 'csv', label: 'CSV' }
				]}
				class="shrink-0 flex-nowrap p-0.5 [&_button]:px-2 [&_button]:py-1 [&_button]:text-xs"
			/>
			{#if dl.layerCaveat}
				<p class="text-muted-foreground text-2xs">{msg.download_note()}</p>
			{/if}
			<Button class="w-full" disabled={!dl.hrefs.length} onclick={() => dl.download()}>
				<Download class="size-4" />
				{msg.download_button({ count: dl.hrefs.length })}
			</Button>
		</div>
	{/snippet}
</GroupedList>
