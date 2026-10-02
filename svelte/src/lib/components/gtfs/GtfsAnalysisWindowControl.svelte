<script lang="ts">
	// The time-of-day band service frequency is measured within.
	//
	// A named TCQSM bucket (TCRP 165) OR an explicit band. The vocabulary holds
	// STANDARDS — a city measuring 06:30-20:00 states its own hours here rather than
	// waiting for a code change, which is exactly what the old closed enum forced.
	//
	// Days-of-week are deliberately NOT a control here: a TCQSM bucket is day-scoped
	// by construction ("Saturday daytime" means Saturday), so the backend derives the
	// service days from the window. A redundant day picker would only let the two
	// disagree.
	import { Label } from '#lib/components/ui/label/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { TCQSM_TIME_WINDOWS, type TimeWindow } from '#lib/api/gtfs.js';

	let {
		value,
		onchange
	}: {
		value: TimeWindow | undefined;
		onchange: (value: TimeWindow) => void;
	} = $props();

	// Labels for the buckets in `TCQSM_TIME_WINDOWS` (the single list `timeWindowIsValid`
	// checks names against — keeping a second copy here is how a name ends up offered by
	// the picker and rejected by validation). Each shows the hours it stands for, so a
	// reader need not go look the name up.
	const LABELS: Record<(typeof TCQSM_TIME_WINDOWS)[number], string> = {
		weekday_am_peak: 'Weekday AM peak (07:00–10:00)',
		weekday_midday: 'Weekday midday (10:00–15:00)',
		weekday_pm_peak: 'Weekday PM peak (15:00–18:00)',
		weekday_evening: 'Weekday evening (18:00–22:00)',
		weekday_night: 'Weekday night (22:00–06:00)',
		saturday_daytime: 'Saturday daytime (09:00–18:00)',
		sunday_daytime: 'Sunday daytime (09:00–18:00)'
	};

	const CUSTOM = 'custom';

	// The buckets, then the escape hatch — one list so the picker cannot drift
	// from `TCQSM_TIME_WINDOWS`.
	const OPTIONS = [
		...TCQSM_TIME_WINDOWS.map((preset) => ({ value: preset as string, label: LABELS[preset] })),
		{ value: CUSTOM, label: 'Custom…' }
	];

	// `TimeWindow` is `string | {start,end}`, so `typeof value === 'object'` already narrows
	// to the band — no cast, and no `!== null` guard for a null that isn't in the union.
	const band = $derived(typeof value === 'object' ? value : null);
	const selected = $derived(band ? CUSTOM : typeof value === 'string' ? value : 'weekday_am_peak');

	function pick(id: string): void {
		// Seed a custom band from a sane default rather than blank, so switching to
		// "Custom" never leaves the config in a half-built state.
		// The select's options are exactly TCQSM_TIME_WINDOWS + CUSTOM, so the
		// non-custom branch is a preset literal by construction.
		onchange(id === CUSTOM ? { start: '07:00:00', end: '19:00:00' } : (id as TimeWindow));
	}

	// COMMIT on blur/Enter (native `onchange`), not per keystroke (`oninput`).
	// `onchange` here fans the value into every feed AND re-runs the GTFS preflight for
	// each of them, so an `oninput` binding fired ~8 preflight POSTs per feed while the
	// user typed "06:30:00" — most of them on half-built, invalid bands.
	function setBand(part: 'start' | 'end', next: string): void {
		onchange({ start: band?.start ?? '', end: band?.end ?? '', [part]: next });
	}
</script>

<div class="space-y-2">
	<Label for="gtfs-window">Analysis window</Label>
	<Select id="gtfs-window" value={selected} options={OPTIONS} onvalue={pick} />

	{#if band}
		<div class="flex items-center gap-2">
			<Input
				aria-label="Window start"
				placeholder="07:00:00"
				value={band.start}
				onchange={(e) => setBand('start', e.currentTarget.value)}
			/>
			<span class="text-muted-foreground text-sm">to</span>
			<Input
				aria-label="Window end"
				placeholder="19:00:00"
				value={band.end}
				onchange={(e) => setBand('end', e.currentTarget.value)}
			/>
		</div>
		<p class="text-muted-foreground text-xs">
			<code>HH:MM:SS</code>, applied to every feed. A window crossing midnight uses GTFS
			<code>&gt;24h</code>
			notation — <code>22:00:00</code> to <code>30:00:00</code>, never
			<code>06:00:00</code>.
		</p>
	{:else}
		<p class="text-muted-foreground text-xs">
			Service frequency is measured within this band, across every feed. Standard buckets carry
			their own day — “Saturday daytime” measures Saturdays. Choose <strong>Custom…</strong> for any other
			hours.
		</p>
	{/if}
</div>
