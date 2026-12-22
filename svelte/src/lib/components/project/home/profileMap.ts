/** The raster a measure's map draws: its address, that of the squares with no result
 *  and how far their search went, and where it stands: not read yet, kept from readers
 *  by a run, or known (then null is none). */
export type MapRaster = {
	url: string | null;
	none: string | null;
	horizon: number | null;
	state: 'pending' | 'busy' | 'ready';
};

/** What the map paints: the rasters of one measure and their classes. */
export type MapFrame = {
	value: string | null;
	none: string | null;
	breaks: number[];
	ramp: string[];
};
