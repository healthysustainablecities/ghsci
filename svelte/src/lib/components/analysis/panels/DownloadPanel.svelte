<script lang="ts">
	// Panel: take results away. The report, one PDF per language: View opens it in
	// a new tab in the browser's own PDF viewer, Download saves it. Below it, tick
	// indicators and input layers, choose a format, download — one file per layer,
	// served by the export endpoints as attachments, so plain same-origin links do
	// the work and nothing is buffered here.
	import { untrack } from 'svelte';
	import { SvelteMap, SvelteSet } from 'svelte/reactivity';
	import { Download, FileText } from '@lucide/svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { Checkbox } from '#lib/components/ui/checkbox/index.js';
	import * as RadioGroup from '#lib/components/ui/radio-group/index.js';
	import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
	import { formatNumber, languageName } from '#lib/utils.js';
	import { apiFetch } from '#lib/api/client.js';
	import { apiProblemFromResponse } from '#lib/api/submit.js';
	import * as msg from '#lib/paraglide/messages.js';

	let { workspace }: { workspace: AnalysisWorkspace } = $props();

	type Format = 'geojson' | 'csv';
	let format = $state<Format>('geojson');
	// The indicator on the map starts ticked: it is what most downloads are for.
	const metricKeys = new SvelteSet<string>(
		untrack(() => (workspace.selectedFamilyKey ? [workspace.selectedFamilyKey] : []))
	);
	const layerSlugs = new SvelteSet<string>();

	const hrefs = $derived([
		...workspace.metrics
			.filter((metric) => metricKeys.has(metric.key))
			.map(
				(metric) =>
					`/api/v1/projects/${workspace.projectId}/indicator-results/${metric.paint.item.result_set_id}/export?format=${format}`
			),
		...workspace.layers
			.filter((layer) => layerSlugs.has(layer.type_slug))
			.map((layer) => `/api/v1/projects/${workspace.projectId}/layers/${layer.type_slug}/export`)
	]);

	// What the report section says, and offers, when the PDFs are not current.
	const reportNote = $derived.by(() => {
		const status = workspace.reports.status;
		if (status === 'updating') return { text: msg.download_being_made(), action: null };
		if (workspace.pendingPhases.includes('report_generation'))
			return {
				text: workspace.reports.items.length
					? msg.analysis_report_run_updates()
					: msg.analysis_report_run_makes(),
				action: null
			};
		const note =
			status === 'stale'
				? { text: msg.download_stale(), action: msg.download_update_report() }
				: status === 'failed'
					? { text: msg.download_failed(), action: msg.download_try_again() }
					: status === 'absent' && workspace.metrics.length
						? { text: msg.download_not_made(), action: msg.download_make_report() }
						: null;
		// The server refuses a second run while one is active.
		return note && workspace.runActive ? { ...note, action: null } : note;
	});

	const legacyTables = $derived([
		['indicators_region', msg.download_legacy_region()],
		['indicators_grid', msg.download_legacy_grid()],
		['indicators_sample_points', msg.download_legacy_points()]
	]);
	const legacyFormats = [
		['geoparquet', 'GeoParquet'],
		['gpkg', 'GeoPackage']
	];

	// Why a legacy table was refused (409: run the analysis again), per table.
	const legacyErrors = new SvelteMap<string, string>();

	// Fetched, not a plain link: a refusal's reason must reach the reader, and a
	// browser drops a failed attachment silently.
	async function downloadLegacy(event: MouseEvent, layer: string): Promise<void> {
		event.preventDefault();
		const href = (event.currentTarget as HTMLAnchorElement).href;
		legacyErrors.delete(layer);
		let response: Response;
		try {
			response = await apiFetch(href);
		} catch {
			legacyErrors.set(layer, msg.download_legacy_failed());
			return;
		}
		if (!response.ok) {
			const problem = await apiProblemFromResponse(response, msg.download_legacy_failed());
			legacyErrors.set(layer, problem.message);
			return;
		}
		const disposition = response.headers.get('content-disposition') ?? '';
		const url = URL.createObjectURL(await response.blob());
		const anchor = document.createElement('a');
		anchor.href = url;
		// The server names the file (ASCII, so always the quoted form).
		anchor.download = /filename="([^"]+)"/.exec(disposition)?.[1] ?? layer;
		anchor.click();
		URL.revokeObjectURL(url);
	}

	function toggle(set: SvelteSet<string>, key: string, on: boolean): void {
		if (on) set.add(key);
		else set.delete(key);
	}

	function download(): void {
		// ponytail: one link click per file, spaced so Safari does not keep only the
		// last; a server-side zip if the browser's "multiple files" prompt annoys.
		hrefs.forEach((href, i) =>
			setTimeout(() => {
				const link = document.createElement('a');
				link.href = href;
				link.download = '';
				link.click();
			}, i * 300)
		);
	}
</script>

{#snippet heading(text: string)}
	<h2 class="text-muted-foreground px-1 text-2xs font-semibold tracking-wide uppercase">
		{text}
	</h2>
{/snippet}

<div class="min-w-0 space-y-3" data-testid="download-panel">
	{#if workspace.reports.items.length || reportNote}
		<section class="space-y-1">
			{@render heading(msg.download_report())}
			<ul>
				{#each workspace.reports.items as report (report.report_id)}
					{@const language = languageName(report.language)}
					<li class="flex items-center gap-3 rounded-md px-1.5 py-1 text-sm">
						<FileText class="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
						<span class="min-w-0 flex-1 truncate">{language}</span>
						<a
							href={report.view_url}
							target="_blank"
							rel="noopener"
							aria-label={msg.report_view_label({ language })}
							class="hover:bg-accent text-primary shrink-0 rounded px-1.5 py-0.5 text-xs font-medium"
						>
							{msg.report_view()}
						</a>
						<a
							href={report.download_url}
							download
							aria-label={msg.report_download_label({ language })}
							class="hover:bg-accent text-muted-foreground hover:text-foreground shrink-0 rounded px-1.5 py-0.5 text-xs"
						>
							{msg.report_download()}
						</a>
					</li>
				{/each}
			</ul>
			{#if reportNote}
				<div class="flex items-center gap-2 px-1">
					<p class="text-muted-foreground flex-1 text-2xs">{reportNote.text}</p>
					{#if reportNote.action}
						<Button variant="outline" size="sm" onclick={() => workspace.updateReport()}>
							{reportNote.action}
						</Button>
					{/if}
				</div>
			{/if}
		</section>
	{/if}

	{#if workspace.metrics.length}
		<section class="space-y-1">
			{@render heading(msg.download_indicators())}
			<ul>
				{#each workspace.metrics as metric (metric.key)}
					<li>
						<label class="hover:bg-accent flex items-center gap-3 rounded-md px-1.5 py-1.5 text-sm">
							<Checkbox
								checked={metricKeys.has(metric.key)}
								onCheckedChange={(on) => toggle(metricKeys, metric.key, on)}
							/>
							<span class="min-w-0 flex-1 truncate">{metric.label}</span>
							{#if metric.key === workspace.selectedFamilyKey}
								<span class="text-muted-foreground shrink-0 text-xs">{msg.download_on_map()}</span>
							{/if}
						</label>
					</li>
				{/each}
			</ul>
		</section>
	{/if}

	{#if workspace.layers.length}
		<section class="space-y-1">
			{@render heading(msg.download_layers())}
			<ul>
				{#each workspace.layers as layer (layer.type_slug)}
					<li>
						<label class="hover:bg-accent flex items-center gap-3 rounded-md px-1.5 py-1.5 text-sm">
							<Checkbox
								checked={layerSlugs.has(layer.type_slug)}
								onCheckedChange={(on) => toggle(layerSlugs, layer.type_slug, on)}
							/>
							<span class="min-w-0 flex-1 truncate">
								{layer.name}
							</span>
							<span class="text-muted-foreground shrink-0 font-mono text-xs tabular-nums">
								{formatNumber(layer.count)}
							</span>
						</label>
					</li>
				{/each}
			</ul>
		</section>
	{/if}

	{#if workspace.metrics.length}
		<!-- Legacy GHSCI's three output tables, one link per format; a refusal's
			 reason shows under its table. -->
		<section class="space-y-1">
			{@render heading(msg.download_legacy())}
			<ul>
				{#each legacyTables as [layer, table] (layer)}
					<li class="flex items-center gap-3 rounded-md px-1.5 py-1 text-sm">
						<span class="min-w-0 flex-1 truncate">{table}</span>
						{#each legacyFormats as [fmt, name] (fmt)}
							<a
								href={`/api/v1/projects/${workspace.projectId}/exports/legacy/${layer}?format=${fmt}`}
								download
								onclick={(event) => downloadLegacy(event, layer)}
								aria-label={msg.download_legacy_label({ table, format: name })}
								class="hover:bg-accent text-muted-foreground hover:text-foreground shrink-0 rounded px-1.5 py-0.5 text-xs"
							>
								{name}
							</a>
						{/each}
					</li>
					{#if legacyErrors.get(layer)}
						<li class="text-destructive px-1.5 text-2xs" role="alert">{legacyErrors.get(layer)}</li>
					{/if}
				{/each}
			</ul>
			<p class="text-muted-foreground px-1 text-2xs">{msg.download_legacy_note()}</p>
		</section>
	{/if}

	<!-- Pinned to the bottom of the scrolling panel, so the button stays in reach
		 under a long indicator list. -->
	<section class="bg-card sticky bottom-0 space-y-2 border-t pt-3">
		{@render heading(msg.download_format())}
		<RadioGroup.Root
			value={format}
			onValueChange={(value) => (format = value as Format)}
			aria-label={msg.download_format()}
			class="flex gap-4 px-1"
		>
			{#each [['geojson', 'GeoJSON'], ['csv', 'CSV']] as [value, label] (value)}
				<RadioGroup.Item {value}>
					{#snippet child({ props, checked })}
						<button {...props} class="flex items-center gap-2 text-sm">
							<span
								aria-hidden="true"
								class={[
									'flex size-4 items-center justify-center rounded-full border',
									checked ? 'border-primary' : 'border-input'
								]}
							>
								{#if checked}<span class="bg-primary size-2 rounded-full"></span>{/if}
							</span>
							{label}
						</button>
					{/snippet}
				</RadioGroup.Item>
			{/each}
		</RadioGroup.Root>
		<Button class="w-full" disabled={!hrefs.length} onclick={download}>
			<Download class="size-4" />
			{msg.download_button({ count: hrefs.length })}
		</Button>
		<p class="text-muted-foreground px-1 text-2xs">
			{msg.download_note()}
		</p>
	</section>
</div>
