// The reusable choropleth kit — pure, framework-agnostic core shared by ANY
// choropleth in the app (Explore map, Results map, legend, histogram). Import from
// `$lib/choropleth`. Colour palettes live in `components/explore/palettes` and the
// MapLibre render adapters (`choroplethFillPaint`/`choroplethCirclePaint`) in
// `components/explore/paint` — both consume the `ChoroplethScale` produced here.
export {
	classify,
	dedupeBreaks,
	DEFAULT_CLASSIFICATION,
	MIN_CLASSES,
	MAX_CLASSES,
	type ClassMethod,
	type Classification
} from './classification';
export {
	choroplethScale,
	classCounts,
	classIndex,
	colorForValue,
	sampleRamp,
	scaleNote,
	type ChoroplethScale
} from './scale';
export { fixedScaleFor, type FixedScale } from './fixedScales';
