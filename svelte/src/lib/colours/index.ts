// The map colours and classes, shared with the PDF report: `src/ghsci/colours.json`
// says which scale a topic, metric or layer of data is drawn on, and in how many
// classes, and this module reads it as `ghsci.colours` does. Colour says
// what is measured, and darker means more.

export type ScaleName = 'access' | 'amount' | 'vegetation' | 'heat' | 'midpoint';

/** Every scale, by name. */
export const SCALES = Object.keys(__COLOURS__.scales) as ScaleName[];

/** The study area's outline and fill. */
export const STUDY_AREA = __COLOURS__.study_area;

/** The land of the study area under the data, in the dark theme: it keeps the dark
 *  end of a scale apart from the basemap. It does not give 3:1 contrast with it
 *  (measured: 1.22 to 1.91). The report is light and does not draw it. */
export const STUDY_AREA_GROUND_DARK = __COLOURS__.study_area_ground_dark;

/** The classes of a map of shares, or of one classed by the city's own values. */
export const CLASSES = __COLOURS__.classes;

/** Where the classes of a walking distance meet, in metres. */
export const WALKING_LIMITS_M: readonly number[] = __COLOURS__.walking_distance_km.map((km) =>
	Math.round(km * 1000)
);

/** `n` colours evenly along a scale, lowest first; one is its highest. */
export function scaleColours(name: ScaleName, n: number, reversed = false): string[] {
	const stops = __COLOURS__.scales[name].map((colour) =>
		[1, 3, 5].map((at) => parseInt(colour.slice(at, at + 2), 16))
	);
	const colours = Array.from({ length: n }, (_, step) => {
		const at = (n > 1 ? step / (n - 1) : 1) * (stops.length - 1);
		const low = Math.min(Math.floor(at), stops.length - 2);
		const channels = stops[low].map((from, i) =>
			Math.floor(from + (stops[low + 1][i] - from) * (at - low) + 0.5)
		);
		return `#${channels.map((c) => c.toString(16).padStart(2, '0')).join('')}`;
	});
	return reversed ? colours.reverse() : colours;
}

/** A published metric's scale: its own, or its topic's. A topic from a newer server
 *  is drawn as an amount rather than not at all. */
export const scaleOfMetric = (key: string, topic: string): ScaleName =>
	__COLOURS__.metrics[key]?.scale ?? __COLOURS__.topics[topic] ?? 'amount';

/** The limits a metric's classes always span, where its values have a meaning of their
 *  own (0 is average; a class from 1 to 5); null: they follow the city's values. */
export const rangeOfMetric = (key: string): readonly [number, number] | null =>
	__COLOURS__.metrics[key]?.range ?? null;

/** A raster layer of data's scale. */
export const scaleOfLayer = (id: string): ScaleName => __COLOURS__.layers[id] ?? 'amount';
