<script lang="ts">
	// The days and hours the timetables are measured in. By default the days are
	// picked on the server from the timetables themselves (a full weekday week
	// they all run, near legacy's late-spring window) and the hours are the
	// methodology's; both can be set here instead.
	import ChoiceGroup from '#lib/components/settings/ChoiceGroup.svelte';
	import { Button } from '#lib/components/ui/button/index.js';
	import { DatePicker } from '#lib/components/ui/date-picker/index.js';
	import { Label } from '#lib/components/ui/label/index.js';
	import {
		formatPicked,
		gtfsDate,
		weekdayOf,
		weekOf,
		windowDays,
		type GtfsDays,
		type TimeWindow
	} from '#lib/api/gtfs.js';
	import { problemOf } from '#lib/api/submit.js';
	import type { GtfsSource } from '#lib/stores/project.svelte.js';
	import GtfsAnalysisWindowControl from './GtfsAnalysisWindowControl.svelte';
	import * as m from '#lib/paraglide/messages.js';
	import { getLocale } from '#lib/paraglide/runtime.js';

	let {
		feeds,
		days,
		error = null,
		onchange
	}: {
		feeds: GtfsSource[];
		/** The server's answer for the saved draft (`GET …/gtfs/days`). */
		days: GtfsDays | undefined;
		/** Why it could not answer (days or hours it cannot use, among others). */
		error?: unknown;
		onchange: (next: GtfsSource[]) => void;
	} = $props();

	const first = $derived(feeds[0]?.params);
	const stated = $derived(
		first?.representative_date && feeds.every((f) => sameDays(f, feeds[0]))
			? { representative_date: first.representative_date, date_range: first.date_range ?? null }
			: null
	);
	// The days the hours measure, read from the timetables' own hours: the days
	// route answers for the draft as last saved, which may be for other hours.
	const analysed = $derived(measuredBy(first?.time_window as TimeWindow | undefined));

	function measuredBy(hours: TimeWindow | undefined): readonly string[] {
		if (first?.service_days?.length) return first.service_days;
		return hours === undefined ? (days?.default_hours.days ?? []) : windowDays(hours);
	}
	const hoursLabel = (hours: GtfsDays['hours']) =>
		m.gtfs_hours_value({
			days: hours.days.length === 5 ? m.gtfs_weekdays() : dayNames(hours.days),
			start: hours.start.slice(0, 5),
			end: hours.end.slice(0, 5)
		});

	function sameDays(a: GtfsSource, b: GtfsSource): boolean {
		return (
			a.params.representative_date === b.params.representative_date &&
			String(a.params.date_range) === String(b.params.date_range)
		);
	}

	function dayNames(names: readonly string[]): string {
		return names
			.map((n) => gtfsDate(sampleDate(n)).toLocaleDateString(getLocale(), { weekday: 'long' }))
			.join(', ');
	}

	// A date that falls on the named weekday (5 Jan 2026 is a Monday).
	function sampleDate(name: string): string {
		const order = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday'];
		return `202601${String(5 + order.indexOf(name)).padStart(2, '0')}`;
	}

	let changing = $state(false);
	let kind = $state<'week' | 'day'>('week');
	let picked = $state('');
	// A single day must be one the hours measure (a Sunday is not, on weekdays).
	const offDay = $derived(
		kind === 'day' &&
			picked &&
			analysed.length &&
			!(analysed as readonly string[]).includes(weekdayOf(picked))
			? picked
			: null
	);

	function write(params: (p: GtfsSource['params']) => GtfsSource['params']): void {
		onchange(feeds.map((f) => ({ ...f, params: params({ ...f.params }) })));
	}

	function useAutomatic(): void {
		write((p) => {
			delete p.representative_date;
			delete p.date_range;
			return p;
		});
		changing = false;
	}

	function applyDays(): void {
		if (!picked || offDay) return;
		const dates = kind === 'day' ? { representative_date: picked } : weekOf(picked, analysed);
		write((p) => {
			delete p.date_range;
			return { ...p, ...dates };
		});
		changing = false;
	}

	// Days set that the new hours do not measure (a Monday under Saturday's hours)
	// go back to being picked from the timetables: every timetable's, the days
	// they share or its own, so none is saved with days the run refuses.
	function setHours(next: TimeWindow | undefined): void {
		const measured = measuredBy(next);
		write((p) => {
			if (next === undefined) delete p.time_window;
			else p.time_window = next;
			if (
				measured.length &&
				p.representative_date &&
				!measured.includes(weekdayOf(p.representative_date))
			) {
				delete p.representative_date;
				delete p.date_range;
			}
			return p;
		});
	}
</script>

<section
	aria-labelledby="gtfs-when"
	class="bg-card text-card-foreground space-y-5 rounded-xl border p-6 shadow-sm"
>
	<h2 id="gtfs-when" class="text-base font-semibold">{m.gtfs_day_and_hours()}</h2>

	{#if feeds.length === 0}
		<dl class="grid grid-cols-[8rem_minmax(0,1fr)] gap-x-4 gap-y-2 text-sm">
			<dt class="text-muted-foreground">{m.gtfs_days_label()}</dt>
			<dd>{m.gtfs_days_when_added()}</dd>
			<dt class="text-muted-foreground">{m.gtfs_hours()}</dt>
			<dd>{days ? m.gtfs_default_hours({ hours: hoursLabel(days.default_hours) }) : ''}</dd>
		</dl>
	{:else}
		<div class="flex flex-wrap items-start justify-between gap-3">
			<div class="min-w-0" aria-live="polite">
				<p class="text-muted-foreground text-xs">{m.gtfs_days_label()}</p>
				{#if stated}
					<p class="mt-0.5 text-lg font-semibold tabular-nums">
						{formatPicked(stated, analysed)}
					</p>
					<p class="text-muted-foreground mt-0.5 text-sm">{m.gtfs_days_set_by_you()}</p>
				{:else if days?.pick?.shared}
					<!-- The server's pick, for the hours it was picked for. -->
					<p class="mt-0.5 text-lg font-semibold tabular-nums">
						{formatPicked(days.pick.shared, days.hours.days)}
					</p>
					<p class="text-muted-foreground mt-0.5 text-sm">
						{days.hours.days.length > 1 ? m.gtfs_days_picked_week() : m.gtfs_days_picked_day()}
					</p>
				{:else if days?.pick?.kind === 'per_feed'}
					<p class="mt-0.5 text-sm">{m.gtfs_days_per_feed()}</p>
				{:else if error}
					<p class="text-destructive mt-0.5 text-sm" role="alert">
						{problemOf(error)?.detail ?? m.gtfs_days_failed()}
					</p>
				{:else}
					<p class="text-muted-foreground mt-0.5 text-sm">{m.gtfs_days_picking()}</p>
				{/if}
			</div>
			<div class="flex flex-wrap gap-2">
				{#if stated}
					<Button variant="outline" size="sm" onclick={useAutomatic}>
						{m.gtfs_days_automatic()}
					</Button>
				{/if}
				<Button
					variant="outline"
					size="sm"
					aria-expanded={changing}
					onclick={() => (changing = !changing)}
				>
					{m.gtfs_change()}
				</Button>
			</div>
		</div>

		{#if changing}
			<div class="space-y-3 rounded-lg border p-4">
				<ChoiceGroup
					value={kind}
					onValueChange={(v) => (kind = v)}
					labelledby="gtfs-when"
					choices={[
						{ value: 'week', label: m.gtfs_choice_week(), description: m.gtfs_choice_week_hint() },
						{ value: 'day', label: m.gtfs_choice_day(), description: m.gtfs_choice_day_hint() }
					]}
				/>
				<div class="space-y-1.5">
					<Label for="gtfs-day">{kind === 'week' ? m.gtfs_week_of() : m.gtfs_day()}</Label>
					<DatePicker id="gtfs-day" bind:value={picked} />
					{#if offDay}
						<p class="text-destructive text-sm" role="alert">
							{m.gtfs_day_not_measured({
								day: formatPicked({ representative_date: offDay }, analysed)
							})}
						</p>
					{/if}
				</div>
				<Button size="sm" disabled={!picked || !!offDay} onclick={applyDays}>
					{m.gtfs_use_these_days()}
				</Button>
			</div>
		{/if}

		<div class="max-w-md">
			<GtfsAnalysisWindowControl
				value={first?.time_window as TimeWindow | undefined}
				defaultLabel={days ? m.gtfs_default_hours({ hours: hoursLabel(days.default_hours) }) : ''}
				onchange={setHours}
			/>
		</div>
	{/if}
</section>
