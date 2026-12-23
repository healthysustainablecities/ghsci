/** The raster a measure's map draws: its address, that of the squares with no result
 *  and how far their search went, and where it stands: not read yet, kept from readers
 *  by a run, or known (then null is none). */
export type MapRaster = {
	url: string | null;
	none: string | null;
	horizon: number | null;
	state: 'pending' | 'busy' | 'ready';
};

/** What the map paints, the rasters of one measure and their classes, with the legend
 *  and the words that go with them and with no other. */
export type MapFrame = {
	value: string | null;
	none: string | null;
	breaks: number[];
	ramp: string[];
	/** The far end of the scale, for squares whose walk is past the search. */
	beyond: string;
	bands: string[];
	/** The benchmark: how many classes along the legend it is, and its words. */
	mark: { at: number; label: string } | null;
	title: string;
	/** The map in words. */
	label: string;
	/** How far a walking map's search went, in metres. */
	horizon: number | null;
	/** Squares with no street are left uncoloured. */
	streets: boolean;
};
