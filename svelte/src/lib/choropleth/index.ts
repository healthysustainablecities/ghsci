// The reusable choropleth kit — pure, framework-agnostic core shared by ANY
// choropleth in the app (the results map and its legend). Import from
// `#lib/choropleth`. Colour palettes live in `components/layers/palettes` and the
// MapLibre render adapter (`choroplethFillPaint`) in `components/layers/paint` —
// both consume the `ChoroplethScale` produced here.
export {
	DEFAULT_CLASSIFICATION,
	MIN_CLASSES,
	MAX_CLASSES,
	type ClassMethod,
	type Classification
} from './classification';
export { choroplethScale, type ChoroplethScale } from './scale';
export { emptyBelowFor, fixedScaleFor, isCount } from './fixedScales';
export { legendClasses, type ClassTally, type LegendClass } from './legend';
export { distributionBars, distributionLimits, type DistributionBar } from './distribution';
