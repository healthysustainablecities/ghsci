// What the downloads list ticks and offers: the indicators and layers chosen, the
// format, the links they make, the report's note, and the legacy-table fetch.
// Plain same-origin links do the work; nothing is buffered here.
import { SvelteMap, SvelteSet } from 'svelte/reactivity';
import type { AnalysisWorkspace } from '#lib/analysis/workspace.js';
import { apiFetch } from '#lib/api/client.js';
import { apiProblemFromResponse } from '#lib/api/submit.js';
import * as msg from '#lib/paraglide/messages.js';

export type DownloadFormat = 'geojson' | 'csv';

export function createDownloads(workspace: AnalysisWorkspace) {
	let format = $state<DownloadFormat>('geojson');
	// The indicator on the map starts ticked: it is what most downloads are for.
	const metricKeys = new SvelteSet<string>(
		workspace.selectedFamilyKey ? [workspace.selectedFamilyKey] : []
	);
	// By feature type: one file holds every layer drawn from it.
	const layerSlugs = new SvelteSet<string>();
	// Why a legacy table was refused (409: run the analysis again), per table.
	const legacyErrors = new SvelteMap<string, string>();

	const hrefs = $derived([
		...workspace.metrics
			.filter((metric) => metricKeys.has(metric.key))
			.map(
				(metric) =>
					`/api/v1/projects/${workspace.projectId}/indicator-results/${metric.paint.item.result_set_id}/export?format=${format}`
			),
		...workspace.layers
			.map((layer) => layer.type_slug)
			.filter((slug, i, all) => layerSlugs.has(slug) && all.indexOf(slug) === i)
			.map((slug) => `/api/v1/projects/${workspace.projectId}/layers/${slug}/export`)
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

	const legacyHref = (table: string, fmt: string) =>
		`/api/v1/projects/${workspace.projectId}/exports/legacy/${table}?format=${fmt}`;

	return {
		legacyHref,
		get format() {
			return format;
		},
		set format(value: DownloadFormat) {
			format = value;
		},
		metricKeys,
		layerSlugs,
		legacyErrors,
		get hrefs() {
			return hrefs;
		},
		// CSV is for indicators only: layers are GeoJSON, satellite images GeoTIFF.
		get layerCaveat(): boolean {
			return format === 'csv' && layerSlugs.size > 0;
		},
		get reportNote() {
			return reportNote;
		},
		download(): void {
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
		},
		// Fetched, not a plain link: a refusal's reason must reach the reader, and a
		// browser drops a failed attachment silently.
		async downloadLegacy(table: string, fmt: string): Promise<void> {
			const href = legacyHref(table, fmt);
			legacyErrors.delete(table);
			let response: Response;
			try {
				response = await apiFetch(href);
			} catch {
				legacyErrors.set(table, msg.download_legacy_failed());
				return;
			}
			if (!response.ok) {
				const problem = await apiProblemFromResponse(response, msg.download_legacy_failed());
				legacyErrors.set(table, problem.message);
				return;
			}
			const disposition = response.headers.get('content-disposition') ?? '';
			const url = URL.createObjectURL(await response.blob());
			const anchor = document.createElement('a');
			anchor.href = url;
			// The server names the file (ASCII, so always the quoted form).
			anchor.download = /filename="([^"]+)"/.exec(disposition)?.[1] ?? table;
			anchor.click();
			URL.revokeObjectURL(url);
		}
	};
}
