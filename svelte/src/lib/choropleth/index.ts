// The reusable choropleth kit — pure, framework-agnostic core shared by ANY
// choropleth in the app (the results map and its legend). Import from
// `#lib/choropleth`. The colours live in `#lib/colours` and the
// MapLibre render adapter (`choroplethFillPaint`) in `components/layers/paint` —
// both consume the `ChoroplethScale` produced here.
export { DEFAULT_CLASSIFICATION, type Classification } from './classification';
export { choroplethScale, type ChoroplethScale } from './scale';
export {
	classedScale,
	emptyBelowFor,
	fixedScaleFor,
	isCount,
	PERCENT_BREAKS,
	percentText,
	yesNoScale
} from './fixedScales';
export { legendClasses, legendLimits, legendRule, type ClassTally } from './legend';
export { distributionBars, distributionLimits, type DistributionBar } from './distribution';
export {
	exactDistance,
	foldClasses,
	kilometres,
	kilometresText,
	mapRasters,
	walkingBars,
	walkingLegend,
	walkingScale,
	walkReading
} from './walking';
