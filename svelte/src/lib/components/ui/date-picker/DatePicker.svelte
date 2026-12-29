<script lang="ts">
	import { CalendarDays, ChevronLeft, ChevronRight } from '@lucide/svelte';
	import { Calendar } from 'bits-ui';
	import type { DateValue } from '@internationalized/date';
	import { getLocalTimeZone, isSameDay, parseDate, today } from '@internationalized/date';
	import { cn } from '#lib/utils.js';
	import { getLocale } from '#lib/paraglide/runtime.js';
	import * as m from '#lib/paraglide/messages.js';
	import { buttonVariants } from '#lib/components/ui/button/index.js';
	import { Input } from '#lib/components/ui/input/index.js';
	import * as Popover from '#lib/components/ui/popover/index.js';

	let {
		id,
		value = $bindable(''),
		onValueChange,
		'aria-invalid': ariaInvalid = false,
		'aria-describedby': describedby,
		class: className
	}: {
		id?: string;
		value?: string;
		onValueChange?: (value: string) => void;
		'aria-invalid'?: boolean | 'true' | 'false';
		'aria-describedby'?: string;
		class?: string;
	} = $props();

	let open = $state(false);
	const selected = $derived(parseYyyymmdd(value));
	/** What the field shows: the date, or what is being typed over it. */
	let text = $derived(formatDate(parseYyyymmdd(value)));

	function parseYyyymmdd(yyyymmdd: string): DateValue | undefined {
		const [, year, month, day] = /^(\d{4})(\d{2})(\d{2})$/.exec(yyyymmdd) ?? [];
		if (!year) return undefined;
		try {
			return parseDate(`${year}-${month}-${day}`);
		} catch {
			return undefined;
		}
	}

	const FORMAT = new Intl.DateTimeFormat(getLocale(), {
		day: '2-digit',
		month: '2-digit',
		year: 'numeric'
	});

	// The field order and separators THIS locale's formatter actually emits —
	// `mm/dd/yyyy` in en-US, `dd/mm/yyyy` in it-IT, `yyyy/mm/dd` in ja-JP. Derived
	// from `FORMAT` rather than restated: with a hardcoded dd/mm, re-typing the date
	// the field itself rendered (`03/05/2026` for 5 March, en-US) commits 3 May.
	const PARTS = FORMAT.formatToParts(new Date(2000, 0, 2));
	const FIELD_ORDER = PARTS.filter(
		(p) => p.type === 'day' || p.type === 'month' || p.type === 'year'
	)
		.map((p) => p.type[0])
		.join('');
	// Each field's letters in the reader's language: `dd/mm/aaaa` in Spanish.
	const FIELD_LETTERS: Record<string, () => string> = {
		day: m.date_field_day,
		month: m.date_field_month,
		year: m.date_field_year
	};
	const PLACEHOLDER = PARTS.map((p) => FIELD_LETTERS[p.type]?.() ?? p.value).join('');

	function formatDate(date: DateValue | undefined): string {
		if (!date) return '';
		return FORMAT.format(date.toDate(getLocalTimeZone()));
	}

	function parseText(raw: string): string | null {
		const trimmed = raw.trim();
		if (!trimmed) return '';
		const iso = /^(\d{4})-(\d{2})-(\d{2})$/.exec(trimmed);
		if (iso) return `${iso[1]}${iso[2]}${iso[3]}`;
		const compact = trimmed.replace(/[./\-\s]/g, '');
		if (!/^\d{8}$/.test(compact)) return null;
		// Four leading digits can only be a year in any locale, so the stored
		// `yyyymmdd` stays pasteable whatever order `FIELD_ORDER` holds.
		if (/^\d{4}/.test(trimmed)) return compact;
		const fields: Record<string, string> = {};
		let at = 0;
		for (const field of FIELD_ORDER) {
			const width = field === 'y' ? 4 : 2;
			fields[field] = compact.slice(at, at + width);
			at += width;
		}
		return `${fields.y}${fields.m}${fields.d}`;
	}

	function commit(next: string): void {
		value = next;
		text = formatDate(selected);
		onValueChange?.(next);
	}

	function handleTextInput(raw: string): void {
		text = raw;
		const parsed = parseText(raw);
		if (parsed !== null && parsed !== value && parseYyyymmdd(parsed)) commit(parsed);
	}

	function handleBlur(): void {
		const parsed = parseText(text);
		if (parsed !== null && parseYyyymmdd(parsed)) commit(parsed);
		else text = formatDate(selected);
	}

	function handleCalendarValue(next: DateValue | undefined): void {
		if (!next) return;
		commit(next.toString().replaceAll('-', ''));
		open = false;
	}
</script>

<Popover.Root bind:open>
	<div class={cn('relative', className)}>
		<Input
			{id}
			type="text"
			value={text}
			placeholder={PLACEHOLDER}
			aria-invalid={ariaInvalid}
			aria-describedby={describedby}
			class="pr-9"
			oninput={(e) => handleTextInput(e.currentTarget.value)}
			onblur={handleBlur}
		/>
		<Popover.Trigger
			aria-label={m.date_choose()}
			class={cn(
				buttonVariants({ variant: 'ghost', size: 'icon-sm' }),
				'text-muted-foreground hover:text-foreground absolute top-0.5 right-0.5'
			)}
		>
			<CalendarDays class="size-4" />
		</Popover.Trigger>
	</div>

	<Popover.Content align="end" sideOffset={6} class="rounded-lg p-3">
		<Calendar.Root
			type="single"
			value={selected}
			onValueChange={handleCalendarValue}
			placeholder={selected ?? today(getLocalTimeZone())}
			weekStartsOn={1}
			fixedWeeks
			calendarLabel={m.date_choose()}
			class="space-y-3"
		>
			{#snippet children({ months, weekdays })}
				<Calendar.Header class="flex items-center justify-between">
					<Calendar.PrevButton
						aria-label={m.date_previous_month()}
						class={buttonVariants({ variant: 'ghost', size: 'icon-sm' })}
					>
						<ChevronLeft class="size-4" />
					</Calendar.PrevButton>
					<Calendar.Heading class="text-sm font-medium" />
					<Calendar.NextButton
						aria-label={m.date_next_month()}
						class={buttonVariants({ variant: 'ghost', size: 'icon-sm' })}
					>
						<ChevronRight class="size-4" />
					</Calendar.NextButton>
				</Calendar.Header>

				{#each months as month (month.value.toString())}
					<Calendar.Grid class="w-full border-collapse space-y-1">
						<Calendar.GridHead>
							<Calendar.GridRow class="flex">
								<!-- Keyed by INDEX: narrow weekday names are not unique
										 (en-US `M T W T F S S`), and a duplicate key throws, which
										 leaves the calendar button doing nothing. -->
								{#each weekdays as weekday, dayIndex (dayIndex)}
									<Calendar.HeadCell
										class="text-muted-foreground flex size-8 items-center justify-center rounded-md text-[0.75rem] font-normal"
									>
										{weekday}
									</Calendar.HeadCell>
								{/each}
							</Calendar.GridRow>
						</Calendar.GridHead>
						<Calendar.GridBody>
							{#each month.weeks as week, weekIndex (weekIndex)}
								<Calendar.GridRow class="mt-1 flex">
									{#each week as date (date.toString())}
										<Calendar.Cell {date} month={month.value} class="size-8 p-0">
											{#snippet children({ selected: isSelected, disabled: isDisabled })}
												<Calendar.Day
													class={cn(
														'hover:bg-accent hover:text-accent-foreground focus-visible:ring-ring flex size-8 cursor-pointer items-center justify-center rounded-md text-sm outline-hidden focus-visible:ring-2',
														date.month !== month.value.month && 'text-muted-foreground/40',
														isSameDay(date, today(getLocalTimeZone())) &&
															!isSelected &&
															'bg-muted text-foreground',
														isSelected && 'bg-primary text-primary-foreground hover:bg-primary/90',
														isDisabled && 'pointer-events-none opacity-50'
													)}
												/>
											{/snippet}
										</Calendar.Cell>
									{/each}
								</Calendar.GridRow>
							{/each}
						</Calendar.GridBody>
					</Calendar.Grid>
				{/each}
			{/snippet}
		</Calendar.Root>
	</Popover.Content>
</Popover.Root>
