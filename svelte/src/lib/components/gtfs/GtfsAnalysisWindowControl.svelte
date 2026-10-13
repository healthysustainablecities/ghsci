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
	import { slots } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';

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
		weekday_am_peak: m.gtfs_window_weekday_am_peak(),
		weekday_midday: m.gtfs_window_weekday_midday(),
		weekday_pm_peak: m.gtfs_window_weekday_pm_peak(),
		weekday_evening: m.gtfs_window_weekday_evening(),
		weekday_night: m.gtfs_window_weekday_night(),
		saturday_daytime: m.gtfs_window_saturday_daytime(),
		sunday_daytime: m.gtfs_window_sunday_daytime()
	};

	const CUSTOM = 'custom';

	// The buckets, then the escape hatch — one list so the picker cannot drift
	// from `TCQSM_TIME_WINDOWS`.
	const OPTIONS = [
		...TCQSM_TIME_WINDOWS.map((preset) => ({ value: preset as string, label: LABELS[preset] })),
		{ value: CUSTOM, label: m.gtfs_window_custom() }
	];

	// `TimeWindow` is `string | {start,end}`, so `typeof value === 'object'` already narrows
	// to the band — no cast, and no `!== null` guard for a null that isn't in the union.
	const band = $derived(typeof value === 'object' ? value : null);
	const selected = $derived(band ? CUSTOM : typeof value === 'string' ? value : 'weekday_am_peak');

	// How to write a band, with its times as code samples.
	const BAND_SAMPLES = { format: 'HH:MM:SS', from: '22:00:00', to: '30:00:00' } as const;
	const bandHint = slots((marks) => m.gtfs_window_band_hint(marks), ['format', 'from', 'to']);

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
	<Label for="gtfs-window">{m.gtfs_window()}</Label>
	<Select id="gtfs-window" value={selected} options={OPTIONS} onvalue={pick} />

	{#if band}
		<div class="flex items-center gap-2">
			<Input
				aria-label={m.gtfs_window_start()}
				placeholder="07:00:00"
				value={band.start}
				onchange={(e) => setBand('start', e.currentTarget.value)}
			/>
			<span class="text-muted-foreground text-sm">{m.gtfs_window_to()}</span>
			<Input
				aria-label={m.gtfs_window_end()}
				placeholder="19:00:00"
				value={band.end}
				onchange={(e) => setBand('end', e.currentTarget.value)}
			/>
		</div>
		<p class="text-muted-foreground text-xs">
			{#each bandHint as part, i (i)}{#if typeof part === 'string'}{part}{:else}<code
						>{BAND_SAMPLES[part.slot]}</code
					>{/if}{/each}
		</p>
	{:else}
		<p class="text-muted-foreground text-xs">{m.gtfs_window_hint()}</p>
	{/if}
</div>
