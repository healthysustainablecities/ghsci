import type { RegionData } from '$lib/components/region/RegionSelector.svelte';
import type {
    NetworkData,
    OSMData,
    POISData,
    PopulationData,
    RasterData
} from '$lib/components/settings';

export type ProjectConfig = {
	region?: RegionData;
	osm?: OSMData;
	population?: PopulationData;
	pois?: POISData;
	network?: NetworkData;
	raster?: RasterData;
	crs?: string;
	crop_mode?: 'auto' | 'bbox' | 'exact';
};

/**
 * Initializes and normalizes region data from various input formats.
 * Handles place names, bounding boxes, and file-based regions.
 *
 * @param region - Raw region data in various formats
 * @returns Normalized RegionData or undefined if invalid
 */
function initializeRegion(region: unknown): RegionData | undefined {
	if (!region || typeof region !== 'object') return undefined;
	// eslint-disable-next-line @typescript-eslint/no-explicit-any
	const r = region as any;

	if (r.type === 'place' || r.type === 'bounds' || r.type === 'file') {
		return r as RegionData;
	}

	if (typeof r.place === 'string') {
		return {
			type: 'place',
			place: r.place,
			geometry: r.geometry,
			crs: r.crs,
			name: r.name
		};
	}

	if (Array.isArray(r.bounds) && r.bounds.length === 4) {
		return {
			type: 'bounds',
			bounds: r.bounds as [number, number, number, number],
			geometry: r.geometry,
			crs: r.crs,
			name: r.name
		};
	}

	if (typeof r.file === 'string') {
		return {
			type: 'file',
			file: r.file,
			geometry: r.geometry,
			crs: r.crs,
			name: r.name
		};
	}

	return undefined;
}

/**
 * Normalizes raw configuration data into a ProjectConfig object.
 * Handles various input formats and ensures consistent structure.
 *
 * @param raw - Raw configuration data from server or user input
 * @returns Normalized ProjectConfig object
 */
export function normalizeConfig(raw: unknown): ProjectConfig {
	// eslint-disable-next-line @typescript-eslint/no-explicit-any
	const cfg = (raw ?? {}) as any;
	const normalized: ProjectConfig = {};

	const region = initializeRegion(cfg.region);
	if (region) normalized.region = region;

	if (cfg.osm) normalized.osm = cfg.osm as OSMData;
	if (cfg.population) normalized.population = cfg.population as PopulationData;
	if (cfg.pois) normalized.pois = cfg.pois as POISData;
	if (cfg.network) normalized.network = cfg.network as NetworkData;
	if (cfg.raster) normalized.raster = cfg.raster as RasterData;
	if (cfg.crs !== undefined) normalized.crs = cfg.crs;
	if (cfg.crop_mode !== undefined) normalized.crop_mode = cfg.crop_mode;

	return normalized;
}

/**
 * Builds a ProjectConfig object from individual state fields.
 * Uses consistent logic with normalizeConfig for optional fields.
 *
 * @param state - Object containing all project configuration state fields
 * @returns ProjectConfig object with only defined fields
 */
export function getCurrentConfig(state: {
	region?: RegionData;
	osm?: OSMData;
	population?: PopulationData;
	pois?: POISData;
	network?: NetworkData;
	raster?: RasterData;
	crs?: string;
	crop_mode?: 'auto' | 'bbox' | 'exact';
}): ProjectConfig {
	const current: ProjectConfig = {};

	if (state.region) current.region = state.region;
	if (state.osm) current.osm = state.osm;
	if (state.population) current.population = state.population;
	if (state.pois) current.pois = state.pois;
	if (state.network) current.network = state.network;
	if (state.raster) current.raster = state.raster;
	if (state.crs !== undefined) current.crs = state.crs;
	if (state.crop_mode !== undefined) current.crop_mode = state.crop_mode;

	return current;
}
