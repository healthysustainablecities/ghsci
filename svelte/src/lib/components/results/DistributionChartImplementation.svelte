<script lang="ts">
	// Chart implementation for a metric's per-feature values as a hand-rolled SVG histogram —
	// no chart library, just d3-array (binning) + d3-scale (axes) per the project's
	// "D3 for bespoke charts" decision. Bars are coloured by the SAME ChoroplethScale
	// the map paints (via colorForValue), so chart and map share one palette.
	//
	// It is the brush/hover surface of the map↔chart link (shared `selection`):
	//   • hover a bar → selection.hoverRange  → map dims cells outside that bin
	//   • drag a range → local chart preview, then selection.brushedRange on release
	//     → map dims cells outside the committed range
	//   • selection.hoveredValue (from a map cell) → that value's bar gets an accent
	// Range selection is handled by d3-brush, so users can drag, resize, and move
	// the selected range with the standard D3 interaction model.
	import { bin, extent, max as d3max } from 'd3-array';
	import { brushX, type D3BrushEvent, type BrushBehavior } from 'd3-brush';
	import { scaleLinear, scaleLog } from 'd3-scale';
	import { select } from 'd3-selection';
	import { colorForValue, type ChoroplethScale } from '$lib/choropleth';
	import type { ResultsSelection } from '$lib/stores/resultsSelection.svelte';
	import { compact } from '$lib/utils';
	import * as m from '$lib/paraglide/messages';

	let {
		values,
		scale,
		selection,
		kind = 'hist',
		height = 132,
		bins: binCount = 28,
		axisScale = 'linear',
		distributionCount = null
	}: {
		values: ArrayLike<number>;
		scale: ChoroplethScale;
		selection: ResultsSelection;
		kind?: 'hist' | 'violin';
		height?: number;
		bins?: number;
		axisScale?: 'linear' | 'log';
		distributionCount?: number | null;
	} = $props();

	const MARGIN = { top: 16, right: 6, bottom: 20, left: 6 };
	type ValueRange = [number, number] | null;

	let width = $state(0);
	const innerW = $derived(Math.max(0, width - MARGIN.left - MARGIN.right));
	const innerH = $derived(Math.max(0, height - MARGIN.top - MARGIN.bottom));

	function finiteColumn(input: ArrayLike<number>): Float64Array {
		let count = 0;
		for (let index = 0; index < input.length; index += 1)
			if (Number.isFinite(input[index])) count += 1;
		if (count === input.length && input instanceof Float64Array) return input;
		const output = new Float64Array(count);
		let cursor = 0;
		for (let index = 0; index < input.length; index += 1) {
			const value = input[index];
			if (Number.isFinite(value)) output[cursor++] = value;
		}
		return output;
	}
	const finiteValues = $derived(finiteColumn(values));
	// d3's `extent`, NOT `Math.min(...values)`. The spread pushes one argument per
	// value onto the call stack, and a sample_point metric carries one value per
	// point — 243,179 of them for Mexicali — which is a `RangeError: Maximum call
	// stack size exceeded` well before the engine's ~120k argument ceiling. It did
	// not degrade to an empty chart either: the throw came from a $derived during
	// render, so selecting any large sample_point metric took the whole workspace
	// down, map and legend included. `extent` iterates.
	const rawDomain = $derived.by<[number, number]>(() => {
		if (finiteValues.length === 0) return [scale.min, scale.max];
		const [lo, hi] = extent(finiteValues) as [number, number];
		if (lo === hi) return [lo - 1, hi + 1];
		return [lo, hi];
	});
	const effectiveAxisScale = $derived(axisScale === 'log' && rawDomain[0] > 0 ? 'log' : 'linear');
	const domain = $derived.by<[number, number]>(() => {
		if (effectiveAxisScale === 'log')
			return [Math.max(Number.MIN_VALUE, rawDomain[0]), rawDomain[1]];
		return rawDomain;
	});
	const x = $derived.by(() => {
		if (effectiveAxisScale === 'log')
			return scaleLog().domain(domain).range([0, innerW]).clamp(true);
		return scaleLinear().domain(domain).range([0, innerW]).clamp(true);
	});
	const brushTop = $derived(0.5);
	const brushBottom = $derived(innerH - 0.5);
	const brushHeight = $derived(Math.max(1, brushBottom - brushTop));

	// Thresholds must fall strictly INSIDE the domain. `x.ticks()` returns both
	// endpoints, and d3's `bin` only drops the ones `<= domain[0]` — a threshold
	// equal to `domain[1]` survives and becomes a final zero-width bin `[max, max]`
	// that swallows every value exactly at the maximum. On a bounded indicator that
	// is not a rounding-error tail: "% with access" is 100 for every cell inside the
	// walk isochrone, so a quarter of the cells landed in a bin drawn at the 0.5px
	// floor — a full-height hairline pinned to the right edge, which reads as a
	// rendering glitch and is too narrow to hover or brush.
	const bars = $derived.by(() => {
		if (innerW <= 0 || finiteValues.length === 0) return [];
		const thresholds = x.ticks(binCount).filter((t) => t > domain[0] && t < domain[1]);
		return bin().domain(domain).thresholds(thresholds)(finiteValues);
	});
	const yMax = $derived(d3max(bars, (b) => b.length) ?? 0);
	const y = $derived(
		scaleLinear()
			.domain([0, yMax || 1])
			.range([innerH, 0])
	);

	// Violin view: mirrored density from the same bins as the histogram. This keeps
	// the distribution shape readable for dense sample-point metrics without
	// inventing individual point positions.
	function smoothCounts(counts: number[]): number[] {
		if (counts.length <= 2) return counts;
		return counts.map((v, i) => {
			const a = counts[Math.max(0, i - 1)];
			const b = counts[Math.min(counts.length - 1, i + 1)];
			return (a + 2 * v + b) / 4;
		});
	}
	const violin = $derived.by(() => {
		if (kind !== 'violin' || bars.length === 0) return { area: '', lineTop: '', lineBottom: '' };
		const counts = smoothCounts(bars.map((b) => b.length));
		const maxCount = Math.max(...counts, 1);
		const center = innerH / 2;
		const maxHalf = Math.max(4, innerH / 2 - 6);
		const body = bars.map((b, i) => {
			const x0 = x(b.x0 ?? domain[0]);
			const x1 = x(b.x1 ?? domain[1]);
			const half = (counts[i] / maxCount) * maxHalf;
			return { x: (x0 + x1) / 2, top: center - half, bottom: center + half };
		});
		const first = bars[0];
		const last = bars[bars.length - 1];
		const points = [
			{ x: x(first.x0 ?? domain[0]), top: center, bottom: center },
			...body,
			{ x: x(last.x1 ?? domain[1]), top: center, bottom: center }
		];
		if (points.length === 0) return { area: '', lineTop: '', lineBottom: '' };
		const top = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x},${p.top}`).join(' ');
		const bottom = [...points]
			.reverse()
			.map((p, i) => `${i === 0 ? 'L' : 'L'}${p.x},${p.bottom}`)
			.join(' ');
		const lineBottom = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${p.x},${p.bottom}`).join(' ');
		return { area: `${top} ${bottom} Z`, lineTop: top, lineBottom };
	});

	let brushing = $state(false);
	let draftBrushRange = $state<ValueRange>(null);
	let draftHoverRange = $state<ValueRange>(null);
	let hoverCommitTimer: ReturnType<typeof setTimeout> | null = null;
	const HOVER_MAP_SETTLE_MS = 75;
	const displayRange = $derived(
		brushing ? draftBrushRange : (draftHoverRange ?? selection.activeRange)
	);
	const sameRange = (a: ValueRange, b: ValueRange) =>
		(a === null && b === null) || (!!a && !!b && a[0] === b[0] && a[1] === b[1]);

	function commitHoverRange(r: ValueRange) {
		if (hoverCommitTimer) clearTimeout(hoverCommitTimer);
		hoverCommitTimer = setTimeout(() => {
			hoverCommitTimer = null;
			selection.setHoverRange(r);
		}, HOVER_MAP_SETTLE_MS);
	}

	function clearHoverCommit() {
		if (hoverCommitTimer) clearTimeout(hoverCommitTimer);
		hoverCommitTimer = null;
	}

	function clearDraftRanges() {
		draftBrushRange = null;
		draftHoverRange = null;
		clearHoverCommit();
	}

	// A bin overlaps the displayed range (local brush preview ⊕ committed range)?
	function inActive(x0: number, x1: number): boolean {
		const r = displayRange;
		return !r || (x1 > r[0] && x0 < r[1]);
	}
	// The bar that holds the value the user is hovering on the MAP gets an accent.
	function isHoveredValue(x0: number, x1: number): boolean {
		const v = selection.hoveredValue;
		return v != null && v >= x0 && v < x1;
	}
	// --- D3 brush: select, resize, and move a value range ----------------------
	let brushEl = $state<SVGGElement>();
	let brushBehavior = $state<BrushBehavior<unknown> | null>(null);
	let syncingBrush = false;

	function rangeFromBrush(selectionPx: D3BrushEvent<unknown>['selection']): ValueRange {
		if (!selectionPx || !Array.isArray(selectionPx)) return null;
		const [a, b] = selectionPx as [number, number];
		if (Math.abs(b - a) < 4) return null;
		return [x.invert(Math.min(a, b)), x.invert(Math.max(a, b))];
	}
	function binEdgesAt(px: number): ValueRange {
		const v = x.invert(px);
		const b = bars.find((d) => v >= (d.x0 ?? 0) && v <= (d.x1 ?? 0));
		return b ? [b.x0 ?? 0, b.x1 ?? 0] : null;
	}
	function localBrushX(e: MouseEvent): number {
		const rect = (e.currentTarget as SVGGElement).getBoundingClientRect();
		return Math.max(0, Math.min(innerW, e.clientX - rect.left));
	}
	function onBrushHover(e: MouseEvent) {
		if (e.buttons !== 0 || selection.brushedRange !== null) return;
		const range = binEdgesAt(localBrushX(e));
		if (sameRange(draftHoverRange, range)) return;
		draftHoverRange = range;
		commitHoverRange(range);
	}
	function onBrushLeave(e: MouseEvent) {
		if (e.buttons !== 0 || selection.brushedRange !== null) return;
		draftHoverRange = null;
		clearHoverCommit();
		selection.setHoverRange(null);
	}

	function previewBrush(event: D3BrushEvent<unknown>) {
		brushing = true;
		draftBrushRange = rangeFromBrush(event.selection);
		draftHoverRange = null;
		clearHoverCommit();
		selection.setHoverRange(null);
	}
	function onBrushStart(event: D3BrushEvent<unknown>) {
		if (syncingBrush) return;
		previewBrush(event);
	}
	function onBrush(event: D3BrushEvent<unknown>) {
		if (syncingBrush) return;
		previewBrush(event);
	}
	function onBrushEnd(event: D3BrushEvent<unknown>) {
		if (syncingBrush) return;
		const committedRange = rangeFromBrush(event.selection);
		selection.setBrush(committedRange);
		selection.setHoverRange(null);
		clearDraftRanges();
		brushing = false;
	}
	$effect(() => {
		if (!brushEl || innerW <= 0 || innerH <= 0) return;
		const behavior = brushX<unknown>()
			.extent([
				[0.5, brushTop],
				[Math.max(0.5, innerW - 0.5), brushBottom]
			])
			.on('start', onBrushStart)
			.on('brush', onBrush)
			.on('end', onBrushEnd);
		brushBehavior = behavior;
		const g = select<SVGGElement, unknown>(brushEl);
		g.call(behavior);
		g.selectAll<SVGRectElement, unknown>('.selection').attr('rx', 3).attr('ry', 3);
		g.selectAll<SVGRectElement, unknown>('.handle')
			.attr('y', brushTop)
			.attr('height', brushHeight)
			.attr('width', 18);
		return () => {
			g.on('.brush', null);
			clearHoverCommit();
			brushBehavior = null;
		};
	});
	$effect(() => {
		if (!brushEl || !brushBehavior) return;
		if (brushing) return;
		const r = selection.brushedRange;
		const px: [number, number] | null = r
			? [Math.max(0, Math.min(innerW, x(r[0]))), Math.max(0, Math.min(innerW, x(r[1])))]
			: null;
		syncingBrush = true;
		select<SVGGElement, unknown>(brushEl).call(brushBehavior.move, px);
		queueMicrotask(() => {
			syncingBrush = false;
		});
	});

	function clearBrush() {
		selection.setBrush(null);
		selection.setHoverRange(null);
		clearDraftRanges();
		brushing = false;
		if (brushEl && brushBehavior) {
			syncingBrush = true;
			select<SVGGElement, unknown>(brushEl).call(brushBehavior.move, null);
			queueMicrotask(() => {
				syncingBrush = false;
			});
		}
	}

	function selectedBinIndex(): number {
		const range = selection.brushedRange;
		if (!range) return -1;
		const midpoint = (range[0] + range[1]) / 2;
		return bars.findIndex((bar) => midpoint >= (bar.x0 ?? 0) && midpoint <= (bar.x1 ?? 0));
	}

	/** Keyboard equivalent of the pointer brush. One key selects one complete
	 *  statistical bin; repeated arrows traverse the distribution without
	 *  requiring pixel-precise interaction. */
	function onChartKeydown(event: KeyboardEvent): void {
		if (event.key === 'Escape') {
			if (selection.brushedRange) {
				event.preventDefault();
				clearBrush();
			}
			return;
		}
		if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key) || bars.length === 0)
			return;
		event.preventDefault();
		const current = selectedBinIndex();
		const index =
			event.key === 'Home'
				? 0
				: event.key === 'End'
					? bars.length - 1
					: event.key === 'ArrowLeft'
						? Math.max(0, current < 0 ? bars.length - 1 : current - 1)
						: Math.min(bars.length - 1, current < 0 ? 0 : current + 1);
		const bar = bars[index];
		selection.setBrush([bar.x0 ?? domain[0], bar.x1 ?? domain[1]]);
		selection.setHoverRange(null);
		clearDraftRanges();
	}

	const brush = $derived(selection.brushedRange);
	const activeLabel = $derived.by(() => {
		const r = displayRange;
		if (!r || innerW <= 0) return null;
		const lo = Math.max(domain[0], Math.min(r[0], r[1]));
		const hi = Math.min(domain[1], Math.max(r[0], r[1]));
		const x0 = Math.max(0, Math.min(innerW, x(lo)));
		const x1 = Math.max(0, Math.min(innerW, x(hi)));
		const label = `${compact(lo)} – ${compact(hi)}`;
		const labelWidth = Math.min(innerW, Math.max(54, label.length * 5.5 + 12));
		const mid = (x0 + x1) / 2;
		const labelX = Math.max(0, Math.min(innerW - labelWidth, mid - labelWidth / 2));
		return { label, labelX, labelWidth };
	});
	const filterAnnouncement = $derived(
		brush
			? m.distribution_filter_active({ minimum: compact(brush[0]), maximum: compact(brush[1]) })
			: m.distribution_filter_cleared()
	);
</script>

<div class="w-full" bind:clientWidth={width} data-testid="distribution-chart" data-kind={kind}>
	{#if bars.length === 0}
		<p class="text-muted-foreground py-6 text-center text-xs">{m.distribution_empty()}</p>
	{:else}
		<div
			role="slider"
			tabindex="0"
			aria-label={m.distribution_filter_label()}
			aria-describedby="distribution-keyboard-help"
			aria-keyshortcuts="ArrowLeft ArrowRight Home End Escape"
			aria-orientation="horizontal"
			aria-valuemin="0"
			aria-valuemax={Math.max(0, bars.length - 1)}
			aria-valuenow={Math.max(0, selectedBinIndex())}
			aria-valuetext={filterAnnouncement}
			class="focus-visible:ring-ring rounded-sm focus-visible:ring-2 focus-visible:outline-none"
			onkeydown={onChartKeydown}
		>
			<p id="distribution-keyboard-help" class="sr-only">
				{m.distribution_filter_instructions()}
			</p>
			<p class="sr-only" role="status" aria-live="polite">{filterAnnouncement}</p>
			<svg {width} {height} role="img" aria-label={m.distribution_label()} class="block">
				<g transform={`translate(${MARGIN.left},${MARGIN.top})`}>
					{#if kind === 'violin'}
						<!-- Tokens, not literals: SVG presentation attributes can't take
						 `var()`, so the theme-aware colours arrive as Tailwind fill-/stroke-
						 utilities. `busy` is the app's blue status mark, which already has a
						 light and a dark value. -->
						<line
							x1={0}
							y1={innerH / 2}
							x2={innerW}
							y2={innerH / 2}
							class="stroke-muted-foreground"
							opacity="0.18"
						/>
						<path d={violin.area} class="fill-busy" opacity="0.36" />
						<path
							d={violin.lineTop}
							fill="none"
							class="stroke-busy-foreground"
							stroke-width="1.6"
						/>
						<path
							d={violin.lineBottom}
							fill="none"
							class="stroke-busy-foreground"
							stroke-width="1.6"
						/>
					{:else}
						{#each bars as b, i (i)}
							{@const bx = x(b.x0 ?? 0)}
							{@const bw = Math.max(0.5, x(b.x1 ?? 0) - x(b.x0 ?? 0) - 1)}
							{@const by = y(b.length)}
							<rect
								data-testid="bar"
								x={bx}
								y={by}
								width={bw}
								height={Math.max(0, innerH - by)}
								fill={colorForValue(scale, ((b.x0 ?? 0) + (b.x1 ?? 0)) / 2)}
								opacity={inActive(b.x0 ?? 0, b.x1 ?? 0) ? 1 : 0.22}
								class:stroke-foreground={isHoveredValue(b.x0 ?? 0, b.x1 ?? 0)}
								stroke-width="1.5"
							/>
						{/each}
					{/if}

					<!-- Hover preview band (the sticky selection itself is rendered by d3-brush
					 with move/resize handles). -->
					{#if displayRange && !brush && !brushing}
						{@const lo = Math.max(domain[0], displayRange[0])}
						{@const hi = Math.min(domain[1], displayRange[1])}
						{@const bx0 = Math.round(x(lo)) + 0.5}
						{@const bx1 = Math.round(x(hi)) + 0.5}
						{@const bw = Math.max(1, bx1 - bx0)}
						<rect
							x={bx0}
							y={brushTop}
							width={bw}
							height={brushHeight}
							class="fill-foreground/15 stroke-foreground/55"
							stroke-width="1.5"
							stroke-dasharray="3 2"
							vector-effect="non-scaling-stroke"
						/>
					{/if}

					<g
						bind:this={brushEl}
						class="results-brush"
						role="group"
						aria-label="Selected value range"
						onmousemove={onBrushHover}
						onmouseleave={onBrushLeave}
					></g>

					{#if activeLabel}
						<g class="pointer-events-none" transform={`translate(${activeLabel.labelX}, -13)`}>
							<!-- Opaque chip + opaque text: the old 54%-alpha slate was legible only
							 because it sat on a dark card, and it read as a smudge in light mode. -->
							<rect
								width={activeLabel.labelWidth}
								height="14"
								rx="3"
								class="fill-popover stroke-border"
							/>
							<text
								x={activeLabel.labelWidth / 2}
								y="10"
								text-anchor="middle"
								class="fill-popover-foreground text-[9px] tabular-nums"
							>
								{activeLabel.label}
							</text>
						</g>
					{/if}

					<!-- Baseline -->
					<line x1={0} y1={innerH} x2={innerW} y2={innerH} stroke="currentColor" opacity="0.15" />
				</g>
				<!-- Min / max bounds -->
				<text x={MARGIN.left} y={height - 6} class="fill-muted-foreground text-[10px] tabular-nums">
					{compact(domain[0])}
				</text>
				<text
					x={width - MARGIN.right}
					y={height - 6}
					text-anchor="end"
					class="fill-muted-foreground text-[10px] tabular-nums"
				>
					{compact(domain[1])}
				</text>
			</svg>
		</div>
		<table class="sr-only">
			<caption>
				{distributionCount === null
					? m.distribution_table_caption()
					: m.distribution_table_caption_approximate()}
			</caption>
			<thead>
				<tr>
					<th scope="col">{m.distribution_range()}</th>
					<th scope="col">
						{distributionCount === null
							? m.distribution_frequency()
							: m.distribution_sample_frequency()}
					</th>
				</tr>
			</thead>
			<tbody>
				{#each bars as bar (`${bar.x0}:${bar.x1}`)}
					<tr>
						<td>{compact(bar.x0 ?? 0)} – {compact(bar.x1 ?? 0)}</td>
						<td>{compact(bar.length)}</td>
					</tr>
				{/each}
			</tbody>
		</table>

		<div class="text-muted-foreground flex h-4 items-center justify-between gap-2 text-[10px]">
			{#if brush}
				<button class="hover:text-foreground underline" onclick={clearBrush}
					>{m.distribution_clear()}</button
				>
			{:else}
				<span class="truncate">{m.distribution_pointer_help()}</span>
			{/if}
			<!-- The only y reference the chart has — the bars carry no axis, so without it
				 a bimodal indicator is two spikes of unknown weight. -->
			<span class="shrink-0 tabular-nums">
				{#if distributionCount === null}
					{m.distribution_peak({ peak: compact(yMax), total: compact(finiteValues.length) })}
				{:else}
					{m.distribution_approximate({ total: compact(distributionCount) })}
				{/if}
			</span>
		</div>
	{/if}
</div>

<style>
	:global(.results-brush .overlay) {
		cursor: crosshair;
		fill: transparent;
		pointer-events: all;
		touch-action: none;
	}

	/* Plain CSS (not an SVG attribute), so `var()` works here — same `busy` token
	   the violin uses, so the selection follows the theme. */
	:global(.results-brush .selection) {
		fill: var(--busy);
		fill-opacity: 0.16;
		stroke: var(--busy-foreground);
		stroke-opacity: 0.9;
		stroke-width: 1.5px;
		vector-effect: non-scaling-stroke;
	}

	:global(.results-brush .handle) {
		fill: transparent;
		stroke: none;
	}

	:global(.results-brush .handle--w),
	:global(.results-brush .handle--e) {
		cursor: ew-resize;
	}
</style>
