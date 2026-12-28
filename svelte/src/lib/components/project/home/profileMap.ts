import type { ComponentProps } from 'svelte';
import { rasterUrl, type accessViewQuery } from '#lib/api/access.js';
import { statusOf } from '#lib/api/submit.js';
import {
	foldClasses,
	walkingLegend,
	walkingScale,
	type ChoroplethScale,
	type ClassTally
} from '#lib/choropleth/index.js';
import type GraduatedLegend from '#lib/components/layers/GraduatedLegend.svelte';

/** The raster a measure's map draws: its address, that of the squares with no result,
 *  what its legend counts, and where it stands: not read yet, kept from readers by a
 *  run, or known (then a null address is none). */
export type MapRaster = {
	url: string | null;
	none: string | null;
	/** The classes and the legend it brings; null where they are its measure's. */
	own: Pick<MapFrame, 'scale' | 'legend'> | null;
	/** The squares and residents per class of `own`. */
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

/** The walking map of `view`: where it stands is still to be read, kept from readers by a
 *  run (`unsettled`: there may be one), or known. */
export function walkingMap(
	projectId: string,
	view: ReturnType<typeof accessViewQuery>,
	/** Why the view is unread (`lastFailure`), or null. */
	failure: unknown,
	unsettled: boolean
): MapRaster {
	const { data } = view;
	const scale = data && walkingScale(data.horizon_m);
	return {
		url: rasterUrl(projectId, data?.distance_raster_key),
		none: rasterUrl(projectId, data?.no_result_raster_key),
		own: data && scale ? { scale, legend: walkingLegend(data) } : null,
		tally: data?.classes && scale ? foldClasses(data.classes, scale.breaks) : null,
		resultSetId: null,
		state:
			data === undefined && failure !== null
				? unsettled && statusOf(failure) === 409
					? 'busy'
					: 'ready'
				: // Keys read before this map was shown wait for the server to say they stand.
					view.isPending || (view.isFetching && !view.isFetchedAfterMount)
					? 'pending'
					: 'ready'
	};
}
