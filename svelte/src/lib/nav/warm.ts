// What a page reads before it can draw itself, asked for while the page before it is
// still on screen: the reader goes from one finished page to the next, not through its
// loading states. Nothing here has to succeed: a page asks again for what it lacks.
import type { FetchQueryOptions, QueryClient, QueryKey } from '@tanstack/svelte-query';
import { analysisStateOptions } from '#lib/api/analysis.js';
import { areaSummaryOptions } from '#lib/api/areaSummary.js';
import { citySnapshotsOptions, projectAssetsOptions } from '#lib/api/assets.js';
import { citySummaryOptions } from '#lib/api/citySummary.js';
import { cityResultVersion, projectIndicatorsOptions } from '#lib/api/indicators.js';
import { layerGeojsonOptions, layersManifestOptions } from '#lib/api/layers.js';
import { projectMetricsOptions, savedDisplay } from '#lib/api/metrics.js';
import { configSchemaOptions, regionPreviewOptions } from '#lib/api/queries.js';
import { projectWorkflowStateOptions } from '#lib/api/workflow.js';
import { projectWorkspaceOptions, resultVersion } from '#lib/api/workspace.js';
import { regionPreviewable } from '#lib/region/previewable.js';
import type { ProjectDraftConfig } from '#lib/stores/project.svelte.js';

/** A reader waits this long at most for the next page to be ready. */
const LONGEST_WAIT_MS = 2000;

/** `work`, or null after the longest wait. It never fails. */
export function atMost<T>(work: Promise<T>): Promise<T | null> {
	return Promise.race([
		work.catch(() => null),
		new Promise<null>((resolve) => setTimeout(resolve, LONGEST_WAIT_MS, null))
	]);
}

/** Read what `section` of the project shows first. What was read before is taken as it
 *  is: the page refreshes it. `draft` is the project's settings, null if unread. */
export async function warmPage(
	client: QueryClient,
	projectId: string,
	section: string,
	draft: Promise<ProjectDraftConfig | null>
): Promise<void> {
	// Asked once: a read that fails is the page's to repeat, and does not hold it back.
	const read = <T, K extends QueryKey>(options: FetchQueryOptions<T, Error, T, K>) =>
		client.ensureQueryData({ ...options, retry: false }).catch(() => undefined);
	const metrics = async () => {
		const config = await draft;
		if (config) await read(projectMetricsOptions(projectId, savedDisplay(JSON.stringify(config))));
	};

	/** The study area as the settings draw it. */
	const outline = async () => {
		const region = (await draft)?.region;
		if (region && regionPreviewable(region)) await read(regionPreviewOptions(region));
	};

	const page = section.split('/')[0];
	// The top bar's run chip reads these two on every page.
	const reads: Promise<unknown>[] = [
		read(projectWorkflowStateOptions(projectId)),
		read(analysisStateOptions(projectId))
	];
	if (page === '') {
		reads.push(
			read(projectWorkspaceOptions(projectId)),
			read(projectIndicatorsOptions(projectId)).then(async (listing) => {
				const version = cityResultVersion(listing);
				if (version) await Promise.all([read(citySummaryOptions(projectId, version)), metrics()]);
			}),
			read(layersManifestOptions(projectId)).then(async (manifest) => {
				if (manifest?.layers.some((layer) => layer.type_slug === 'region'))
					await read(layerGeojsonOptions(projectId, 'region', manifest.version ?? null));
				else await outline();
			})
		);
	} else if (page === 'analysis') {
		reads.push(
			read(projectWorkspaceOptions(projectId)).then(async (workspace) => {
				// A project reported by areas opens on them.
				if (!(await draft)?.custom_areas?.report_by_areas) return;
				const version = resultVersion(workspace?.area_indicators.items);
				if (version) await read(areaSummaryOptions(projectId, version));
			}),
			read(layersManifestOptions(projectId)),
			metrics()
		);
	} else if (page === 'data') {
		reads.push(read(projectAssetsOptions(projectId)), read(citySnapshotsOptions(projectId)));
	} else {
		reads.push(read(configSchemaOptions()));
		if (section === 'settings/indicators')
			reads.push(read(projectIndicatorsOptions(projectId)), metrics());
		if (section === 'settings/region') reads.push(outline());
	}
	await Promise.all(reads);
}
