// Friendly names for each ingest pipeline step, keyed by the loader's
// integration_role (the middle segment of a task `node_ref`,
// `<provider>.<role>.<steps>`), so a failed run names the stage that failed
// rather than a bare slug.
//
// Unknown roles (and indicator-compute tasks, whose node_ref is a bare slug)
// fall back to a humanized key.

const STEP_LABELS: Record<string, string> = {
	region: 'Study area',
	raster_grid: 'Population grid',
	grid_cells: 'Grid',
	osm: 'OpenStreetMap',
	network: 'Street network',
	sample_points: 'Sample points',
	gtfs: 'Public transport',
	poi: 'Points of interest',
	open_space: 'Open spaces',
	accessibility: 'Accessibility'
};

/** The loader role encoded in a task `node_ref` (`<provider>.<role>.<steps>`);
 *  for an indicator task (bare slug) the whole ref is the key. */
export function roleFromNodeRef(nodeRef: string): string {
	return nodeRef.includes('.') ? (nodeRef.split('.')[1] ?? nodeRef) : nodeRef;
}

/** Friendly label for a step key — the curated name when known, else the
 *  humanized key (underscores → spaces). */
export function stepLabel(key: string): string {
	return STEP_LABELS[key] ?? key.replace(/_/g, ' ');
}
