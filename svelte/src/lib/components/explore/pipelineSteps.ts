// Friendly presentation for each ingest pipeline step, keyed by the loader's
// integration_role (the middle segment of a task `node_ref`,
// `<provider>.<role>.<steps>`). Drives the Explore "building…" checklist so a
// user watching the build sees what each stage actually does, not a bare slug.
//
// Unknown roles (and indicator-compute tasks, whose node_ref is a bare slug)
// fall back to a humanized key with no description — the checklist still
// renders, it just omits the explanatory line.

export type StepInfo = {
	/** Short display name, e.g. "Street network". */
	label: string;
	/** One-line description of what the step produces. */
	description: string;
};

export const PIPELINE_STEP_INFO: Record<string, StepInfo> = {
	region: {
		label: 'Study area',
		description: 'Resolving the analysis boundary for the region'
	},
	raster_grid: {
		label: 'Population grid',
		description: 'Vectorising the population raster into grid cells'
	},
	grid_cells: {
		label: 'Grid',
		description: 'Building the analysis grid over the study area'
	},
	osm: {
		label: 'OpenStreetMap',
		description: 'Downloading & parsing the OpenStreetMap extract'
	},
	network: {
		label: 'Street network',
		description: 'Constructing the pedestrian street network'
	},
	sample_points: {
		label: 'Sample points',
		description: 'Generating sample points along the network'
	},
	gtfs: {
		label: 'Public transport',
		description: 'Loading transit stops & service frequencies'
	},
	poi: {
		label: 'Points of interest',
		description: 'Locating destinations (shops, services, amenities)'
	},
	open_space: {
		label: 'Open spaces',
		description: 'Mapping parks, plazas & other public open space'
	},
	accessibility: {
		label: 'Accessibility',
		description: 'Computing walkable access from each sample point'
	}
};

/** The loader role encoded in a task `node_ref` (`<provider>.<role>.<steps>`);
 *  for an indicator task (bare slug) the whole ref is the key. */
export function roleFromNodeRef(nodeRef: string): string {
	return nodeRef.includes('.') ? (nodeRef.split('.')[1] ?? nodeRef) : nodeRef;
}

/** Friendly label for a step key — the curated name when known, else the
 *  humanized key (underscores → spaces). */
export function stepLabel(key: string): string {
	return PIPELINE_STEP_INFO[key]?.label ?? key.replace(/_/g, ' ');
}

/** One-line description for a step key, or `null` when none is curated. */
export function stepDescription(key: string): string | null {
	return PIPELINE_STEP_INFO[key]?.description ?? null;
}
