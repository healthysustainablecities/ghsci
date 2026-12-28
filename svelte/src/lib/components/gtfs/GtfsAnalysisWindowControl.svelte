<script lang="ts">
	// The time-of-day band service frequency is measured within.
	//
	// A named TCQSM bucket (TCRP 165) OR an explicit band, for a city whose own hours
	// are no bucket's.
	//
	// Days-of-week are deliberately NOT a control here: a TCQSM bucket is day-scoped
	// by construction ("Saturday daytime" means Saturday), so the backend derives the
	// service days from the window. A redundant day picker would only let the two
	// disagree.
	import { FieldError } from '#lib/components/ui/field-error/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import { Select } from '#lib/components/ui/select/index.js';
	import { bandProblem, bandTime, TCQSM_TIME_WINDOWS, type TimeWindow } from '#lib/api/gtfs.js';
	import { slots } from '#lib/i18n/around.js';
	import * as m from '#lib/paraglide/messages.js';

	let {
		value,
		defaultLabel,
		onchange
	}: {
		/** `undefined`: no timetable states hours, so the methodology's apply. */
		value: TimeWindow | undefined;
		/** The methodology's hours, offered first ("Weekdays 07:00–19:00 (default)"). */
		defaultLabel: string;
		onchange: (value: TimeWindow | undefined) => void;
	} = $props();

	// Each shows the hours it stands for, so a reader need not go look the name up.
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
	const DEFAULT = 'default';

	const OPTIONS = $derived([
		{ value: DEFAULT, label: defaultLabel },
		...TCQSM_TIME_WINDOWS.map((preset) => ({ value: preset as string, label: LABELS[preset] })),
		{ value: CUSTOM, label: m.gtfs_window_custom() }
	]);

	const band = $derived(typeof value === 'object' ? value : null);
	const selected = $derived(typeof value === 'object' ? CUSTOM : (value ?? DEFAULT));

	// How to write a band, with its times as code samples.
	const BAND_SAMPLES = { format: 'HH:MM', from: '22:00', to: '30:00' } as const;
	const bandHint = slots((marks) => m.gtfs_window_band_hint(marks), ['format', 'from', 'to']);

	/** Whole minutes without their seconds, as the hint asks for them. */
	const brief = (time: string) => time.replace(/^(\d+:\d\d):00$/, '$1');

	function pick(id: string): void {
		typed = null;
		if (id === DEFAULT) onchange(undefined);
		// A custom band starts from real hours, so the draft is never half-built.
		else onchange(id === CUSTOM ? { start: '07:00:00', end: '19:00:00' } : (id as TimeWindow));
	}

	// COMMIT on blur/Enter (native `onchange`), not per keystroke (`oninput`): each
	// change is saved to the draft and asks the server for the days again. Only a
	// band the backend can measure is saved; until then the field says what is wrong.
	let typed = $state<{ start: string; end: string } | null>(null);
	const shown = $derived(typed ?? (band && { start: brief(band.start), end: brief(band.end) }));
	const problem = $derived(shown ? bandProblem(shown.start, shown.end) : null);

	function setBand(part: 'start' | 'end', next: string): void {
		const draft = { start: shown?.start ?? '', end: shown?.end ?? '', [part]: next };
		if (bandProblem(draft.start, draft.end)) {
			typed = draft;
			return;
		}
		typed = null;
		onchange({ start: bandTime(draft.start) as string, end: bandTime(draft.end) as string });
	}
</script>

<div class="space-y-2">
	<Label for="gtfs-window">{m.gtfs_hours()}</Label>
	<Select id="gtfs-window" value={selected} options={OPTIONS} onvalue={pick} />

	{#if shown}
		<div class="flex items-center gap-2">
			<Input
				aria-label={m.gtfs_window_start()}
				placeholder="07:00"
				value={shown.start}
				aria-invalid={problem ? true : undefined}
				aria-describedby={problem ? 'gtfs-window-problem' : undefined}
				onchange={(e) => setBand('start', e.currentTarget.value)}
			/>
			<span class="text-muted-foreground text-sm">{m.gtfs_window_to()}</span>
			<Input
				aria-label={m.gtfs_window_end()}
				placeholder="19:00"
				value={shown.end}
				aria-invalid={problem ? true : undefined}
				aria-describedby={problem ? 'gtfs-window-problem' : undefined}
				onchange={(e) => setBand('end', e.currentTarget.value)}
			/>
		</div>
		<FieldError
			id="gtfs-window-problem"
			message={problem &&
				(problem === 'time' ? m.gtfs_window_bad_time() : m.gtfs_window_end_before_start())}
		/>
		<p class="text-muted-foreground text-xs">
			{#each bandHint as part, i (i)}{#if typeof part === 'string'}{part}{:else}<code>
						{BAND_SAMPLES[part.slot]}
					</code>{/if}{/each}
		</p>
	{/if}
</div>
