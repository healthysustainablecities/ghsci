<script lang="ts">
	// How people are spread over a metric's values: a bar per range, as tall as its
	// share of the people, in the map's colours. Knows no metric: the caller gives
	// the bars, the target and how a value reads.
	//
	// `small` is a picture with a name, its first and last limits beneath, so the
	// bars have a scale, and room above them: it fills the bar it stands in.
	// `full` adds the axis, a line that reads the bar pointed at (else the target),
	// and the same figures as a table for a screen reader.
	import type { DistributionBar } from '#lib/choropleth/index.js';
	import { shareText } from '#lib/components/layers/shareText.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		bars,
		target,
		format,
		label,
		size
	}: {
		bars: DistributionBar[];
		/** Always a limit between two bars; null: nothing to mark. */
		target: number | null;
		format: (value: number) => string;
		label: string;
		size: 'small' | 'full';
	} = $props();

	const HEIGHT = 100;
	const AXIS_LABELS = 5;

	const tallest = $derived(Math.max(...bars.map((bar) => bar.share)));
	/** How many bars stand left of the target. */
	const targetAt = $derived(target === null ? -1 : bars.findIndex((bar) => bar.low === target));
	/** The limits that get a label: every nth, the target always among them. */
	const ticks = $derived.by(() => {
		const every = Math.ceil((bars.length - 1) / AXIS_LABELS);
		return bars
			.map((bar, index) => ({ value: bar.low, index }))
			.filter(
				(tick): tick is { value: number; index: number } =>
					tick.value !== null && (tick.index - Math.max(targetAt, 1)) % every === 0
			);
	});

	const ends = $derived(
		bars.length > 1
			? [
					{ value: bars[0].high ?? 0, at: (1 / bars.length) * 100 },
					{ value: bars[bars.length - 1].low ?? 0, at: ((bars.length - 1) / bars.length) * 100 }
				]
			: []
	);

	let pointed = $state<number | null>(null);
	const read = $derived(pointed === null ? undefined : bars[pointed]);

	function range(bar: DistributionBar): string {
		if (bar.low === null) return m.distribution_under({ value: format(bar.high ?? 0) });
		if (bar.high === null) return m.distribution_from({ value: format(bar.low) });
		return m.legend_range({ low: format(bar.low), high: format(bar.high) });
	}
</script>

{#snippet plot()}
	<svg
		viewBox="0 0 {bars.length * 10} {HEIGHT}"
		preserveAspectRatio="none"
		role={size === 'small' ? 'img' : undefined}
		aria-label={size === 'small' ? label : undefined}
		aria-hidden={size === 'full' || undefined}
		class={size === 'small' ? 'mt-1 h-5 w-full' : 'border-border h-28 w-full border-b'}
	>
		{#each bars as bar, index (index)}
			{const height = $derived((bar.share / tallest) * HEIGHT)}
			<!-- Outlined, so the darkest class still shows on a dark card. -->
			<rect
				data-bar
				x={index * 10}
				y={HEIGHT - height}
				width="9"
				{height}
				fill={bar.color}
				vector-effect="non-scaling-stroke"
				class={[
					'stroke-muted-foreground/60 transition-opacity',
					pointed !== null && pointed !== index && 'opacity-50'
				]}
				stroke-width={size === 'full' && height > 0 ? 0.5 : 0}
			/>
		{/each}
		{#if targetAt >= 0}
			<line
				data-target
				x1={targetAt * 10}
				x2={targetAt * 10}
				y1="0"
				y2={HEIGHT}
				stroke="currentColor"
				stroke-width="2"
				stroke-dasharray={size === 'full' ? '4 3' : undefined}
				vector-effect="non-scaling-stroke"
			/>
		{/if}
		{#if size === 'full'}
			<!-- The whole column answers the pointer, however short its bar. -->
			{#each bars as _, index (index)}
				<rect
					data-hit
					role="presentation"
					x={index * 10}
					y="0"
					width="10"
					height={HEIGHT}
					fill="transparent"
					onpointerenter={() => (pointed = index)}
					onpointerleave={(event) => {
						// A lifted finger also leaves: the bar it tapped stays read.
						if (event.pointerType !== 'touch') pointed = null;
					}}
				/>
			{/each}
		{/if}
	</svg>
{/snippet}

{#if size === 'small'}
	{@render plot()}
	<div class="text-muted-foreground text-2xs relative h-3.5 tabular-nums" aria-hidden="true">
		{#each ends as end, index (index)}
			<span data-end class="absolute top-0 -translate-x-1/2 leading-none" style:left="{end.at}%">
				{format(end.value)}
			</span>
		{/each}
	</div>
{:else}
	<div class="tabular-nums">
		{@render plot()}
		<div class="text-muted-foreground text-2xs relative h-4" aria-hidden="true">
			{#each ticks as tick (tick.index)}
				<span
					class={[
						'absolute top-0.5 -translate-x-1/2',
						tick.index === targetAt && 'text-foreground font-medium'
					]}
					style:left="{(tick.index / bars.length) * 100}%"
				>
					{format(tick.value)}
				</span>
			{/each}
		</div>
		<!-- Its room is kept, so nothing moves while bars are pointed at. -->
		<p data-readout class="mt-1 min-h-5 text-xs" aria-hidden={read ? true : undefined}>
			{#if read}
				{range(read)} · <span class="font-medium">{shareText(read.share)}</span>
			{:else if target !== null}
				{m.distribution_target({ value: format(target) })}
			{/if}
		</p>
		<!-- On a wrapper: a table does not shrink to the size `sr-only` gives it. -->
		<div class="sr-only">
			<table aria-label={label}>
				<thead>
					<tr>
						<th scope="col">{m.legend_column_value()}</th>
						<th scope="col">{m.legend_column_people()}</th>
					</tr>
				</thead>
				<tbody>
					{#each bars as bar, index (index)}
						<tr>
							<th scope="row">{range(bar)}</th>
							<td>{shareText(bar.share)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	</div>
{/if}
