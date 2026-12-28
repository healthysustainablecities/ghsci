import { layerGeojsonQuery } from '#lib/api/layers.js';
import { regionPreviewQuery, type RegionInput } from '#lib/api/queries.js';
import type { ProjectWorkspaceManifest } from '#lib/api/workspace.js';
import type { VisibleLayer } from '#lib/analysis/workspace.js';
import { aoiBounds } from '#lib/components/map/aoi.js';
import { regionPreviewable } from '#lib/region/previewable.js';
import {
	loadHiddenCategories,
	loadLayerVisibility,
	loadTopSurface,
	saveHiddenCategories,
	saveLayerVisibility,
	saveTopSurface
} from '#lib/stores/exploreLayerVisibility.js';
import { nextShown, topSurface } from '#lib/components/layers/surfaces.js';

type PreparedLayers = ProjectWorkspaceManifest['prepared_layers'];

/** `top`: the surface that was drawn when the choices were saved. It is stamped as
 *  switched on last, so a reload or a new generation keeps it on top. */
export function seedAnalysisLayers(
	entries: NonNullable<PreparedLayers['items']>,
	saved: Record<string, boolean>,
	top: string | null = null,
	hidden: Record<string, string[]> = {}
): VisibleLayer[] {
	return entries.map((layer) => ({
		...layer,
		visible: saved[layer.id] ?? layer.id === 'region',
		...(layer.id === top ? { shownAt: nextShown() } : {}),
		...(layer.categories ? { hiddenCategories: hidden[layer.id] ?? [] } : {})
	}));
}

/** When the prepared layers are seeded afresh: a new generation, or a file a
 *  layer draws from appearing or changing under the same one (a tile archive
 *  built after the manifest was read, a value raster written at publication). A
 *  layer still seeded with the old address would never draw the new file, or
 *  keep asking for one the server has dropped. */
export function layersSeedKey(projectId: string, prepared: PreparedLayers | undefined): string {
	const files = (prepared?.items ?? [])
		.map((layer) => `${layer.pmtiles_url ?? ''},${layer.raster_url ?? ''}`)
		.join('|');
	return `${projectId}:${prepared?.generation ?? ''}:${files}`;
}

interface AnalysisLayersController {
	readonly layers: VisibleLayer[];
	readonly activeLayers: VisibleLayer[];
	readonly ready: boolean;
	readonly regionInManifest: boolean;
	readonly regionBounds: [number, number, number, number] | null;
	readonly regionBoundsLoading: boolean;
	readonly regionPreviewGeometry: GeoJSON.Geometry | null;
}

/** Owns prepared-layer visibility persistence and the generated/draft region
 * framing fallback. Must be created during component initialisation. */
export function createAnalysisLayersController(
	projectId: () => string,
	preparedLayers: () => PreparedLayers | undefined,
	draftRegion: () => RegionInput | null
): AnalysisLayersController {
	let layers = $state<VisibleLayer[]>([]);
	let seededKey: string | null = null;
	const prepared = $derived(preparedLayers());
	// During a rebuild the manifest still lists the previous generation's layers, but
	// every read of one is refused (409): a run holds the project's database.
	const recomputing = $derived(prepared?.status === 'updating');
	const ready = $derived(
		!recomputing &&
			!!prepared?.items?.some((layer) => layer.id === 'population' && layer.choropleth_attribute)
	);
	// While a run rebuilds them the layers are not drawn: they are the PREVIOUS
	// generation's, and the map would look settled while its numbers are being thrown
	// away. `layers` itself is left intact, so each layer's on/off choice comes back.

	$effect(() => {
		const entries = prepared?.items ?? [];
		const id = projectId();
		const key = layersSeedKey(id, prepared);
		if (!entries.length || key === seededKey) return;
		seededKey = key;
		const saved = loadLayerVisibility(id);
		layers = seedAnalysisLayers(entries, saved, loadTopSurface(id), loadHiddenCategories(id));
	});

	$effect(() => {
		const id = projectId();
		if (id && layers.length) {
			saveLayerVisibility(id, Object.fromEntries(layers.map((layer) => [layer.id, layer.visible])));
			saveTopSurface(id, topSurface(layers));
			saveHiddenCategories(
				id,
				Object.fromEntries(
					layers
						.filter((layer) => layer.hiddenCategories)
						.map((layer) => [layer.id, [...layer.hiddenCategories!]])
				)
			);
		}
	});

	const regionLayer = layerGeojsonQuery(
		projectId,
		() => 'region',
		() => ready,
		() => prepared?.generation ?? null
	);
	const previewable = $derived(regionPreviewable(draftRegion()));
	const preview = regionPreviewQuery(() => (previewable ? draftRegion() : null));
	const regionBounds = $derived(
		aoiBounds(regionLayer.data, true) ??
			(preview.data?.bbox as [number, number, number, number] | undefined) ??
			null
	);

	return {
		get layers() {
			return recomputing ? [] : layers;
		},
		get activeLayers() {
			return recomputing ? [] : layers.filter((layer) => layer.visible);
		},
		get ready() {
			return ready;
		},
		get regionInManifest() {
			return (prepared?.items ?? []).some((layer) => layer.id === 'region');
		},
		get regionBounds() {
			return regionBounds;
		},
		get regionBoundsLoading() {
			return (ready && regionLayer.isPending) || (previewable && preview.isPending);
		},
		get regionPreviewGeometry() {
			return (preview.data?.geometry_geojson as GeoJSON.Geometry | null | undefined) ?? null;
		}
	};
}
