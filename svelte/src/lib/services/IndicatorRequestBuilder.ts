import { api } from '../api/client';
import type { LayerSource, RunIndicatorRequest } from '../../../generated/api';

// =============================================================================
// Constants
// =============================================================================

const NETWORK_KEYS = ['network', 'street'] as const;
const POPULATION_KEYS = ['pop', 'population'] as const;
const DEFAULT_NETWORK_SERVICE_URL = 'osmnx';

// =============================================================================
// Types
// =============================================================================

export interface BuildRunRequestOptions {
	indicatorId: string;
	settings: Record<string, unknown>;
	overrides?: Partial<RunIndicatorRequest> & { parameters?: Record<string, unknown> };
	placeFallback?: string;
}

// =============================================================================
// Helper utilities
// =============================================================================

/** Determine if a layer key refers to a network-like layer. */
function isNetworkLayerKey(key: string): boolean {
	const lower = key.toLowerCase();
	return NETWORK_KEYS.some((k) => lower.includes(k));
}

/** Determine if a layer key refers to a population-like layer. */
function isPopulationLayerKey(key: string): boolean {
	const lower = key.toLowerCase();
	return POPULATION_KEYS.some((k) => (k === 'population' ? lower === k : lower.includes(k)));
}

/** Get a named section from settings as a record. */
function getSection(settings: Record<string, unknown>, name: string): Record<string, unknown> {
	return (settings[name] as Record<string, unknown>) || {};
}

/** Resolve place string from region or fallback. */
function resolvePlace(
	settings: Record<string, unknown>,
	placeFallback?: string
): string | undefined {
	const region = getSection(settings, 'region');
	const regionType = (region['type'] as string) || '';
	const regionPlace =
		(region['place'] as string) ||
		(region['place_name'] as string) ||
		(region['name'] as string) ||
		'';
	if (regionType === 'place' && regionPlace) return regionPlace;
	if (!regionType && placeFallback) return placeFallback;
	return undefined;
}

/** Decide whether a layer should be file or service source type. */
function decideSourceType(
	key: string,
	layerCfg: Record<string, unknown>,
	osmCfg: Record<string, unknown>,
	networkCfg?: Record<string, unknown>
): 'file' | 'service' {
	const uiType = (layerCfg['type'] as string) || '';
	const explicit = (layerCfg['source_type'] as string) || '';

	// Check explicit type in layer config
	if (uiType === 'file' || explicit === 'file') return 'file';
	if (uiType === 'service' || explicit === 'service') return 'service';

	// For network layers, check network config first, then OSM config
	if (isNetworkLayerKey(key)) {
		const networkType = networkCfg ? (networkCfg['type'] as string) : '';
		if (networkType === 'file') return 'file';
		if (networkType === 'service') return 'service';
		// Backward compatibility: check OSM config
		const osmType = (osmCfg['type'] as string) || '';
		if (osmType === 'file') return 'file';
	}

	return 'service';
}

/** Resolve file path with sensible fallbacks (network can fall back to OSM file). */
function resolveFilePath(
	key: string,
	layerCfg: Record<string, unknown>,
	osmCfg: Record<string, unknown>,
	networkCfg?: Record<string, unknown>
): string {
	const path = (layerCfg['file'] as string) || (layerCfg['path'] as string) || '';
	if (path) return path;

	// For network layers, check network config first, then OSM config
	if (isNetworkLayerKey(key)) {
		if (networkCfg && networkCfg['type'] === 'file') {
			return (networkCfg['file'] as string) || '';
		}
		// Backward compatibility: fall back to OSM file
		if (osmCfg['type'] === 'file') {
			return (osmCfg['file'] as string) || '';
		}
	}

	return '';
}

/** Resolve service_url for a layer; network defaults to 'osmnx' when unset. */
function resolveServiceUrl(
	key: string,
	settings: Record<string, unknown>,
	layerCfg: Record<string, unknown>
): string | undefined {
	const networkCfg = getSection(settings, 'network');
	const populationCfg = getSection(settings, 'population');
	const osmCfg = getSection(settings, 'osm');

	if (isNetworkLayerKey(key)) {
		// Check network config first (new pattern)
		if (networkCfg['type'] === 'service') {
			return (networkCfg['service_url'] as string) || DEFAULT_NETWORK_SERVICE_URL;
		}
		// Check OSM config (new pattern)
		if (osmCfg['type'] === 'service') {
			return (osmCfg['service_url'] as string) || DEFAULT_NETWORK_SERVICE_URL;
		}
		// Backward compatibility: check for direct service_url fields
		return (
			(networkCfg['service_url'] as string) ||
			(osmCfg['service_url'] as string) ||
			DEFAULT_NETWORK_SERVICE_URL
		);
	}

	if (isPopulationLayerKey(key)) {
		// Check population config (new pattern)
		if (populationCfg['type'] === 'service') {
			return (populationCfg['service_url'] as string) || undefined;
		}
		// Backward compatibility: if type is 'ghspop', treat as service with service_url 'ghspop'
		if (populationCfg['type'] === 'ghspop') {
			return 'ghspop';
		}
		// Backward compatibility: check for direct service_url field
		return (populationCfg['service_url'] as string) || undefined;
	}

	// For other layers, check layer config
	if (layerCfg['type'] === 'service') {
		return (layerCfg['service_url'] as string) || undefined;
	}

	// Backward compatibility: check for direct service_url field
	return (layerCfg['service_url'] as string) || undefined;
}

/** Build the query object (service parameters + region info). */
function buildQuery(
	key: string,
	settings: Record<string, unknown>,
	_layerCfg: Record<string, unknown>,
	placeFallback?: string
): Record<string, unknown> {
	const networkCfg = getSection(settings, 'network');
	const populationCfg = getSection(settings, 'population');
	const region = getSection(settings, 'region');
	const query: Record<string, unknown> = {};

	// Handle region information - priority: place > geometry > bounds+crs > region object
	const regionType = (region['type'] as string) || '';

	if (regionType === 'place') {
		const place =
			(region['place'] as string) ||
			(region['place_name'] as string) ||
			(region['name'] as string) ||
			'';
		if (place) {
			query.place = place;
		} else if (placeFallback) {
			query.place = placeFallback;
		}
	} else if (regionType === 'bounds') {
		const bounds = region['bounds'] as [number, number, number, number] | undefined;
		const crs = (region['crs'] as string) || 'EPSG:4326';
		if (bounds && bounds.length === 4) {
			query.bounds = bounds;
			query.crs = crs;
		}
	} else if (regionType === 'file') {
		const geometry = region['geometry'];
		if (geometry) {
			query.geometry = geometry;
			if (region['crs']) {
				query.crs = region['crs'];
			}
		}
	} else if (Object.keys(region).length > 0) {
		// If region exists but type is not set, pass the whole region object
		query.region = region;
	} else if (placeFallback) {
		// Fallback to place if no region is set
		query.place = placeFallback;
	}

	if (isNetworkLayerKey(key)) {
		query.network_type = (networkCfg['network_type'] as string) || 'walk';
	} else if (isPopulationLayerKey(key)) {
		if (typeof populationCfg['year'] !== 'undefined') query.year = populationCfg['year'];
		if (typeof populationCfg['resolution'] !== 'undefined')
			query.resolution = populationCfg['resolution'];
	}

	return query;
}

/** Compose a single LayerSource from settings for a given layer key. */
function buildLayerSource(
	key: string,
	settings: Record<string, unknown>,
	placeFallback?: string
): LayerSource {
	// Prefer section-specific config for well-known layers
	const layerCfg = getSection(settings, key);
	const networkCfg = getSection(settings, 'network');
	const populationCfg = getSection(settings, 'population');
	const osmCfg = getSection(settings, 'osm');

	const mergedCfg = isNetworkLayerKey(key)
		? { ...layerCfg, ...networkCfg }
		: isPopulationLayerKey(key)
			? { ...layerCfg, ...populationCfg }
			: layerCfg;

	const sourceType = decideSourceType(key, mergedCfg, osmCfg, networkCfg);

	if (sourceType === 'file') {
		const path = resolveFilePath(key, mergedCfg, osmCfg, networkCfg);
		return { source_type: 'file', path } as unknown as LayerSource;
	}

	const serviceUrl = resolveServiceUrl(key, settings, mergedCfg);
	if (!serviceUrl) {
		throw new Error(`Layer '${key}' (service) requires 'service_url'. Please set it in Settings.`);
	}

	const query = buildQuery(key, settings, mergedCfg, placeFallback);
	const ls: Record<string, unknown> = { source_type: 'service', service_url: serviceUrl };
	if (Object.keys(query).length > 0) ls.query = query;
	return ls as unknown as LayerSource;
}

// =============================================================================
// Public API
// =============================================================================

export async function buildRunRequest(opts: BuildRunRequestOptions): Promise<RunIndicatorRequest> {
	const { indicatorId, settings, overrides, placeFallback } = opts;

	const response = await api.GET('/api/v1/indicators/{indicator_id}/schema', {
		params: {
			path: {
				indicator_id: indicatorId
			}
		}
	});

	if (response.error) {
		throw new Error(response.error.message || 'Failed to get indicator schema');
	}

	const schema = response.data;
	if (!schema) {
		throw new Error('No schema data received');
	}

	const parameters = { ...(overrides?.parameters || {}) } as Record<string, unknown>;
	const layers: Record<string, LayerSource> = {};

	// Build base layers from target schema
	const inputLayers = (schema as unknown as { input_layers?: Record<string, unknown> })
		?.input_layers;
	if (inputLayers && typeof inputLayers === 'object') {
		for (const key of Object.keys(inputLayers)) {
			layers[key] = buildLayerSource(key, settings || {}, placeFallback);
		}
	}

	// Hydrate transitive dependency layers from config using dependency-aware schema endpoint
	try {
		const depResp = await api.GET('/api/v1/indicators/{indicator_id}/schema', {
			params: { path: { indicator_id: indicatorId } },
			query: { include_dependencies: true }
		});
		if (!depResp.error && depResp.data) {
			const depSchemas = (depResp.data as any).dependencies as
				| Array<{ input_layers?: Record<string, unknown> }>
				| undefined;
			if (depSchemas && Array.isArray(depSchemas)) {
				for (const dep of depSchemas) {
					if (dep?.input_layers && typeof dep.input_layers === 'object') {
						for (const key of Object.keys(dep.input_layers)) {
							if (!(key in layers)) {
								layers[key] = buildLayerSource(key, settings || {}, placeFallback);
							}
						}
					}
				}
			}
		}
	} catch (e) {
		// Best effort; if dependency schema not available, skip silently
	}

	const request: RunIndicatorRequest = { parameters, layers };
	if (overrides?.processing_crs) request.processing_crs = overrides.processing_crs;
	if (overrides?.allow_duplicate !== undefined) request.allow_duplicate = overrides.allow_duplicate;
	return request;
}
