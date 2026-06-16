// The map↔chart linking state for the Results explorer, as a small runes class.
// Instantiated per /results page (NOT a global singleton) and passed by reference
// to the map + the distribution chart, so the two views share one reactive source:
//
//   • map cell hover      → `hoveredValue`  → chart accents the bar holding it
//   • chart bar hover     → `hoverRange`    → map previews (dims cells outside it)
//   • chart drag-brush    → `brushedRange`  → map filters (dims cells outside it)
//
// `activeRange` is what the map dims against: a sticky brush wins over a transient
// hover preview. All value-space (the per-feature numeric value), so it stays valid
// across metrics when the picker lands in Slice 3.
export class ResultsSelection {
	/** The chosen indicator's slug, or `null` for the default population view. */
	selectedSlug = $state<string | null>(null);
	/** The chosen indicator's computed result_set id (the values-endpoint key). */
	selectedResultSetId = $state<string | null>(null);

	/** Distribution chart kind. The page defaults it per grain (violin for dense
	 *  per-point metrics, bars for grid cells); the toggle overrides it. */
	chartKind = $state<'hist' | 'violin'>('hist');
	/** X-axis transform for skewed distributions. */
	axisScale = $state<'linear' | 'log'>('linear');
	/** Histogram/violin class count. */
	binCount = $state<number>(28);

	/** Overlay the selected metric's legacy-v0 twin for parity comparison (only
	 *  offered when a computed `__legacy` twin exists). */
	compareLegacy = $state<boolean>(false);

	/** Value of the currently-hovered map feature (drives the chart's bar accent). */
	hoveredValue = $state<number | null>(null);
	/** Transient value range from hovering a chart bar (map preview dim). */
	hoverRange = $state<[number, number] | null>(null);
	/** Sticky value range from dragging a brush on the chart (map filter dim). */
	brushedRange = $state<[number, number] | null>(null);

	/** What the map dims against: the sticky brush, else the hover preview, else none. */
	get activeRange(): [number, number] | null {
		return this.brushedRange ?? this.hoverRange;
	}

	private sameRange(a: [number, number] | null, b: [number, number] | null): boolean {
		return (a === null && b === null) || (!!a && !!b && a[0] === b[0] && a[1] === b[1]);
	}

	/** Pick an indicator to explore (or pass `null` for the default population
	 *  view). The value space changes, so any brush/hover linking is reset. */
	selectMetric(slug: string | null, resultSetId: string | null): void {
		this.selectedSlug = slug;
		this.selectedResultSetId = resultSetId;
		this.compareLegacy = false;
		this.hoveredValue = null;
		this.hoverRange = null;
		this.brushedRange = null;
	}

	/** Point the SAME selected metric at a new result_set id — a recompute mints a
	 *  new id for an unchanged slug, and the values endpoint is keyed by id, so
	 *  without this the page would keep showing the stale (old) result set. The
	 *  value space is the same metric, so chart/compare/brush state is preserved
	 *  (unlike {@link selectMetric}, which is a deliberate metric switch). */
	refreshResultSetId(resultSetId: string): void {
		if (this.selectedResultSetId === resultSetId) return;
		this.selectedResultSetId = resultSetId;
	}

	setCompareLegacy(on: boolean): void {
		this.compareLegacy = on;
	}

	setHoveredValue(v: number | null): void {
		if (this.hoveredValue === v) return;
		this.hoveredValue = v;
	}

	setHoverRange(r: [number, number] | null): void {
		if (this.sameRange(this.hoverRange, r)) return;
		this.hoverRange = r;
	}

	setChartKind(k: 'hist' | 'violin'): void {
		if (this.chartKind === k) return;
		this.chartKind = k;
	}

	setAxisScale(k: 'linear' | 'log'): void {
		if (this.axisScale === k) return;
		this.axisScale = k;
		this.hoverRange = null;
		this.brushedRange = null;
	}

	setBinCount(n: number): void {
		const clamped = Math.max(8, Math.min(80, Math.round(n)));
		if (this.binCount === clamped) return;
		this.binCount = clamped;
		this.hoverRange = null;
		this.brushedRange = null;
	}

	setBrush(r: [number, number] | null): void {
		if (this.sameRange(this.brushedRange, r)) return;
		this.brushedRange = r;
	}

	/** Reset everything, including the chosen metric (e.g. on project change). */
	clear(): void {
		this.selectedSlug = null;
		this.selectedResultSetId = null;
		this.chartKind = 'hist';
		this.axisScale = 'linear';
		this.binCount = 28;
		this.compareLegacy = false;
		this.hoveredValue = null;
		this.hoverRange = null;
		this.brushedRange = null;
	}
}
