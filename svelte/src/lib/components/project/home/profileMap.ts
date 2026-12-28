import type { ComponentProps } from 'svelte';
import type { AccessView } from '#lib/api/access.js';
import type { ChoroplethScale, ClassTally } from '#lib/choropleth/index.js';
import type GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';

/** The raster a measure's map draws: its address, that of the squares with no result,
 *  what its legend counts, and where it stands: not read yet, kept from readers by a
 *  run, or known (then a null address is none). */
export type MapRaster = {
	url: string | null;
	none: string | null;
	/** Of a walking map: what is walked to, and how far it was searched. */
	walk: Pick<AccessView, 'destination' | 'horizon_m'> | null;
	/** The squares and residents per class of a walking map. */
	tally: ClassTally | null;
	/** The grid result it is of, which counts its squares and residents. */
	resultSetId: string | null;
	state: 'pending' | 'busy' | 'ready';
};

/** What the map paints, the rasters of one measure and their classes, with the legend
 *  and the words that go with them and with no other. */
export type MapFrame = Pick<MapRaster, 'tally' | 'resultSetId'> & {
	value: string | null;
	none: string | null;
	scale: ChoroplethScale;
	legend: Pick<
		ComponentProps<typeof GraduatedLegend>,
		'title' | 'fullName' | 'about' | 'notes' | 'format' | 'formatUnit' | 'formatBar' | 'benchmark'
	>;
	/** The map in words. */
	label: string;
};
