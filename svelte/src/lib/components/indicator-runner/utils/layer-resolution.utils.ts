import type { IndicatorSchema, LayerSource } from '../../../generated/api';
import type { ResolvedLayer } from '../types/local.types';

/**
 * Resolve layer configurations from settings for display purposes
 */
export function resolveLayersForDisplay(
	indicator: IndicatorSchema,
	settings: Record<string, unknown>
): ResolvedLayer[] {
	const resolvedLayers: ResolvedLayer[] = [];

	if (!indicator.input_layers) {
		return resolvedLayers;
	}

	// Try to use the existing IndicatorRequestBuilder logic to resolve layers
	// This ensures consistency with how layers are actually resolved for execution
	for (const [layerKey, layerSpec] of Object.entries(indicator.input_layers)) {
		try {
			// This mimics the logic from IndicatorRequestBuilder but for display
			const resolvedLayer = resolveSingleLayer(layerKey, layerSpec, settings);
			resolvedLayers.push(resolvedLayer);
		} catch (error) {
			// If resolution fails, show a fallback entry
			resolvedLayers.push({
				name: layerKey,
				description: layerSpec.description || `${layerKey} layer`,
				sourceType: 'service',
				details: 'Configuration may be incomplete'
			});
		}
	}

	return resolvedLayers;
}

/**
 * Resolve a single layer for display (simplified version of IndicatorRequestBuilder logic)
 */
function resolveSingleLayer(
	layerKey: string,
	layerSpec: any,
	settings: Record<string, unknown>
): ResolvedLayer {
	// Check for explicit layer configuration
	const layerCfg = (settings[layerKey] as Record<string, unknown>) || {};

	// Check for section-specific configurations
	const networkCfg = (settings['network'] as Record<string, unknown>) || {};
	const populationCfg = (settings['population'] as Record<string, unknown>) || {};
	const osmCfg = (settings['osm'] as Record<string, unknown>) || {};

	// Determine source type with fallbacks
	let sourceType: 'file' | 'service' | 'database' = 'service';
	let details = '';

	// Check explicit configuration
	if (layerCfg['source_type'] === 'file' || layerCfg['type'] === 'file') {
		sourceType = 'file';
		details =
			(layerCfg['file'] as string) || (layerCfg['path'] as string) || 'File path not configured';
	} else if (layerCfg['source_type'] === 'database' || layerCfg['type'] === 'database') {
		sourceType = 'database';
		details = (layerCfg['connection'] as string) || 'Database connection not configured';
	} else {
		// Service type - try to determine which service
		sourceType = 'service';

		if (isNetworkLayer(layerKey)) {
			// Network layers
			if (networkCfg['type'] === 'file') {
				sourceType = 'file';
				details = (networkCfg['file'] as string) || 'Network file not configured';
			} else {
				details =
					(networkCfg['service_url'] as string) ||
					(osmCfg['service_url'] as string) ||
					'OSMnx (OpenStreetMap)';
			}
		} else if (isPopulationLayer(layerKey)) {
			// Population layers
			if (populationCfg['type'] === 'file') {
				sourceType = 'file';
				details = (populationCfg['file'] as string) || 'Population file not configured';
			} else {
				details =
					(populationCfg['service_url'] as string) ||
					(populationCfg['type'] === 'ghspop'
						? 'GHSPop (Global Human Settlement)'
						: 'Population service');
			}
		} else {
			// Other layers
			details = (layerCfg['service_url'] as string) || 'Service URL not configured';
		}
	}

	return {
		name: layerKey,
		description: layerSpec.description || `${layerKey} layer (${layerSpec.data_type})`,
		sourceType,
		details
	};
}

/**
 * Check if a layer key represents a network layer
 */
function isNetworkLayer(key: string): boolean {
	const networkKeys = ['network', 'street', 'osm', 'roads'];
	return networkKeys.some((term) => key.toLowerCase().includes(term));
}

/**
 * Check if a layer key represents a population layer
 */
function isPopulationLayer(key: string): boolean {
	const populationKeys = ['pop', 'population', 'people', 'demography'];
	return populationKeys.some((term) => key.toLowerCase().includes(term));
}

/**
 * Get a user-friendly description of layer resolution status
 */
export function getLayerResolutionStatus(
	indicator: IndicatorSchema,
	settings: Record<string, unknown>
): {
	totalLayers: number;
	resolvedLayers: number;
	hasErrors: boolean;
	statusMessage: string;
} {
	const totalLayers = Object.keys(indicator.input_layers || {}).length;
	const resolvedLayers = resolveLayersForDisplay(indicator, settings);

	// Check for layers with error messages
	const hasErrors = resolvedLayers.some(
		(layer) => layer.details?.includes('not configured') || layer.details?.includes('incomplete')
	);

	let statusMessage = '';
	if (totalLayers === 0) {
		statusMessage = 'No input layers required';
	} else if (resolvedLayers.length === totalLayers && !hasErrors) {
		statusMessage = `All ${totalLayers} layers configured`;
	} else if (hasErrors) {
		statusMessage = 'Some layers may need configuration';
	} else {
		statusMessage = `${resolvedLayers.length} of ${totalLayers} layers resolved`;
	}

	return {
		totalLayers,
		resolvedLayers: resolvedLayers.length,
		hasErrors,
		statusMessage
	};
}
