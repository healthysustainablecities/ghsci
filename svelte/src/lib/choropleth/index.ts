// The reusable choropleth kit — pure, framework-agnostic core shared by ANY
// choropleth in the app (the results map and its legend). Import from
// `#lib/choropleth`. The colours live in `#lib/colours` and the
// MapLibre render adapter (`choroplethFillPaint`) in `components/layers/paint` —
// both consume the `ChoroplethScale` produced here.
export { DEFAULT_CLASSIFICATION, type Classification } from './classification';
export { choroplethScale, type ChoroplethScale } from './scale';
export { emptyBelowFor, fixedScaleFor, isCount, PERCENT_BREAKS } from './fixedScales';
export { legendClasses, type ClassTally, type LegendClass } from './legend';
export { distributionBars, distributionLimits, type DistributionBar } from './distribution';
export {
	exactDistance,
	foldClasses,
	kilometres,
	walkingBars,
	walkingScale,
	walkingText
} from './walking';
