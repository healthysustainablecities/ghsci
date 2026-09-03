import { layerGeojsonQuery } from '$lib/api/layers';
import { regionPreviewQuery, type RegionInput } from '$lib/api/queries';
import type { ProjectWorkspaceManifest } from '$lib/api/workspace';
import type { VisibleLayer } from '$lib/analysis/workspace';
import { aoiBounds } from '$lib/components/map/aoi';
import { regionPreviewable } from '$lib/region/previewable';
import { loadLayerVisibility, saveLayerVisibility } from '$lib/stores/exploreLayerVisibility';

type PreparedLayers = ProjectWorkspaceManifest['prepared_layers'];

export function seedAnalysisLayers(
	entries: NonNullable<PreparedLayers['items']>,
	saved: Record<string, boolean>
): VisibleLayer[] {
	return entries.map((layer) => ({
		...layer,
		visible: saved[layer.type_slug] ?? layer.type_slug === 'region'
	}));
}

export interface AnalysisLayersController {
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
	const gridLayer = $derived(
		(prepared?.items ?? []).find(
			(layer) => layer.type_slug === 'grid_cell' && layer.choropleth_attribute
		) ?? null
	);
	const ready = $derived(!!gridLayer && prepared?.status !== 'updating');

	$effect(() => {
		const entries = prepared?.items ?? [];
		const id = projectId();
		const key = `${id}:${prepared?.generation ?? ''}`;
		if (!entries.length || key === seededKey) return;
		seededKey = key;
		const saved = loadLayerVisibility(id);
		layers = seedAnalysisLayers(entries, saved);
	});

	$effect(() => {
		const id = projectId();
		if (id && layers.length) {
			saveLayerVisibility(
				id,
				Object.fromEntries(layers.map((layer) => [layer.type_slug, layer.visible]))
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
			return layers;
		},
		get activeLayers() {
			return layers.filter((layer) => layer.visible);
		},
		get ready() {
			return ready;
		},
		get regionInManifest() {
			return (prepared?.items ?? []).some((layer) => layer.type_slug === 'region');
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
