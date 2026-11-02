import { type ClassValue, clsx } from 'clsx';
import { twMerge } from 'tailwind-merge';
import { tv as tvLite } from 'tailwind-variants/lite';
import { getLocale } from '#lib/paraglide/runtime.js';

export function cn(...inputs: ClassValue[]) {
	return twMerge(clsx(inputs));
}

/** One render's classes merged as the full build of tailwind-variants merges them:
 *  nothing to merge stays as it is. */
function merged(classes: string | undefined): string | undefined {
	return classes ? cn(classes) || undefined : classes;
}

/** tailwind-variants' `tv`, merged through `cn`. The full build bundles a merge of
 *  its own, which put a second copy of tailwind-merge on every page; the lite build
 *  does not merge at all, so its classes (each slot's, for a component with slots)
 *  go through the app's one tailwind-merge here. `ui/variants.test.ts` holds every
 *  component to the classes the full build gives it. */
export const tv = ((...args: Parameters<typeof tvLite>) => {
	const component = tvLite(...args);
	const render = (...props: Parameters<typeof component>) => {
		const result: unknown = component(...props);
		if (typeof result !== 'object' || result === null) return merged(result as string | undefined);
		return Object.fromEntries(
			Object.entries(result as Record<string, (...slot: unknown[]) => string | undefined>).map(
				([slot, classes]) => [slot, (...slotProps: unknown[]) => merged(classes(...slotProps))]
			)
		);
	};
	return Object.assign(render, component);
}) as typeof tvLite;

const numberFormats = new Map<string, Intl.NumberFormat>();
const collators = new Map<string, Intl.Collator>();
const languageNames = new Map<string, Intl.DisplayNames>();

/** The vintage of a fetched population product (e.g. `2025 (projection) · target year
 *  2026`). The project has a target year; the product has the vintages it has. The year
 *  asked for is the project's own, not something recorded on the run (a run is reused
 *  when the same product recurs, so a recorded request would go stale). */
export function formatVintage(
	vintage: { year: number; projection?: boolean | null },
	targetYear?: number | null
): string {
	const used = vintage.projection ? `${vintage.year} (projection)` : String(vintage.year);
	return targetYear != null && targetYear !== vintage.year
		? `${used} · target year ${targetYear}`
		: used;
}

/** Human-readable byte size (e.g. `2.3 MB`, `11.8 MB`, `—` for nullish). The single
 *  canonical formatter — used by the file-upload UI and the /data inventory alike. */
export function formatBytes(size: number | null | undefined): string {
	if (size == null) return '—';
	if (size < 1024) return `${size} B`;
	const units = ['KB', 'MB', 'GB', 'TB'];
	let value = size;
	let unit = 'B';
	for (const next of units) {
		if (value < 1024) break;
		value /= 1024;
		unit = next;
	}
	const digits = value >= 100 ? 0 : 1;
	return `${formatNumber(value, { minimumFractionDigits: digits, maximumFractionDigits: digits })} ${unit}`;
}

/** Number/date formatting follows the UI locale, not the browser's unrelated
 *  OS locale. This prevents an English interface from silently using Italian
 *  separators and becomes automatically correct when another catalog ships. */
export function formatNumber(value: number, options?: Intl.NumberFormatOptions): string {
	const locale = getLocale();
	const key = `${locale}:${JSON.stringify(options ?? {})}`;
	let formatter = numberFormats.get(key);
	if (!formatter) {
		formatter = new Intl.NumberFormat(locale, options);
		numberFormats.set(key, formatter);
	}
	return formatter.format(value);
}

/** A language tag's name in the UI locale ("es" -> "Spanish"); the tag itself
 *  when it is not a well-formed one. */
export function languageName(tag: string): string {
	const locale = getLocale();
	let names = languageNames.get(locale);
	if (!names) {
		names = new Intl.DisplayNames([locale], { type: 'language' });
		languageNames.set(locale, names);
	}
	try {
		return names.of(tag) ?? tag;
	} catch {
		return tag;
	}
}

/** Locale-aware presentation ordering with one cached collator per UI locale. */
export function compareText(a: string, b: string): number {
	const locale = getLocale();
	let collator = collators.get(locale);
	if (!collator) {
		collator = new Intl.Collator(locale, { sensitivity: 'base' });
		collators.set(locale, collator);
	}
	return collator.compare(a, b);
}

/** An instant as a date and a TIME. `—` for nullish or unparseable.
 *
 *  Administration timestamps use this one: a bare date is not enough when
 *  somebody is asking why their invite link does not work ("invited today"
 *  versus "invited five minutes ago"), and a deletion's progress is measured in
 *  minutes. */
export function formatDateTime(value: string | null | undefined): string {
	const parsed = value == null ? null : new Date(value);
	return parsed && !Number.isNaN(parsed.getTime())
		? parsed.toLocaleString(getLocale(), { dateStyle: 'medium', timeStyle: 'short' })
		: '—';
}

/** An instant as a date only — when the time of day is noise (a project's
 *  creation date in the switcher). Same parsing rules as {@link formatDateTime}. */
export function formatDate(value: string | null | undefined): string {
	const parsed = value == null ? null : new Date(value);
	return parsed && !Number.isNaN(parsed.getTime())
		? parsed.toLocaleDateString(getLocale(), {
				year: 'numeric',
				month: 'short',
				day: 'numeric'
			})
		: '—';
}

/** The TIME of day alone, to sit under a {@link formatDate} in a table cell.
 *
 *  A timestamp column is otherwise as wide as "9 Aug 2026, 14:32"; stacked, it
 *  is only as wide as its date, and the second line is free because the row is
 *  already two lines tall for the account cell. Returns `''` — not `—` — for a
 *  missing value, so the caller renders one dash rather than a dash above a
 *  dash. Same parsing rules as {@link formatDateTime}. */
export function formatTime(value: string | null | undefined): string {
	const parsed = value == null ? null : new Date(value);
	return parsed && !Number.isNaN(parsed.getTime())
		? parsed.toLocaleTimeString(getLocale(), { timeStyle: 'short' })
		: '';
}

/** A CALENDAR date (`1975-01-01`) — not an instant, and that is the whole point.
 *  `new Date('1975-01-01')` parses as UTC midnight, which renders as the
 *  PREVIOUS day everywhere west of Greenwich. Built as a local date instead. */
export function formatCalendarDate(value: string | null | undefined): string {
	if (!value) return '—';
	const [y, m, d] = value.split('-').map(Number);
	if (!y || !m || !d) return value;
	return new Date(y, m - 1, d).toLocaleDateString(getLocale(), {
		year: 'numeric',
		month: 'short',
		day: 'numeric'
	});
}

/** An indicator value as people read it, wherever it is shown (city summary, comparison,
 *  map tooltip). `compact` rounds anything under 1000 to an integer, which is right for an
 *  axis tick and wrong for a figure someone reads: a 0-1 index of 0.4353 read "0" and a
 *  share of 99.6 read "100". Keeps about three significant digits below 1000, and two
 *  below 1, so a small rate (0.00067 food courts per km² per 10,000 residents) does not
 *  read "0"; and shows a count of people in full (399,473, not 399k); a density ("people per km²") is not a
 *  count and follows the general rule. A share (the catalog spells its unit with a
 *  leading '%') reads to a tenth, always: "98.0" beside "87.9". */
export function formatHeadline(n: number, unit?: string | null): string {
	if (!Number.isFinite(n)) return '—';
	const u = unit?.trim() ?? '';
	if (/^(people|persons|residents)$/i.test(u)) return formatNumber(Math.round(n));
	if (u.startsWith('%')) {
		return formatNumber(n, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
	}
	const abs = Math.abs(n);
	if (abs >= 1000) return compact(n);
	if (abs > 0 && abs < 1) return formatNumber(n, { maximumSignificantDigits: 2 });
	const digits = abs >= 100 ? 0 : abs >= 10 ? 1 : 2;
	return formatNumber(n, { minimumFractionDigits: 0, maximumFractionDigits: digits });
}

/** Compact number format for axis/legend/badge labels: `1.2M`, `3.4k`, else a
 *  thousands-grouped integer. The single copy — used by the graduated legend, the
 *  distribution chart, and the benchmark card. */
export function compact(n: number): string {
	if (!Number.isFinite(n)) return '—';
	const abs = Math.abs(n);
	if (abs >= 1e6) return `${formatNumber(n / 1e6, { maximumFractionDigits: 1 })}M`;
	if (abs >= 1e3) return `${formatNumber(n / 1e3, { maximumFractionDigits: 1 })}k`;
	return formatNumber(Math.round(n));
}

/** Parse a number input's string value: blank ⇄ `null`, else `Number()`. The single
 *  copy — used by the nullable numeric fields across the settings editors. */
export function numberOrNull(value: string): number | null {
	const trimmed = value.trim();
	return trimmed === '' ? null : Number(trimmed);
}

/** Rank `key` by its position in a declarative display order; unknown keys sort
 *  last (stable). The one presentation-ordering primitive — shared by the
 *  indicator families (`FAMILY_ORDER`) and the data page's asset roles
 *  (`ROLE_ORDER`) so both order the same way and differ only in *what* they
 *  declare. */
export function rankIn(order: readonly string[], key: string): number {
	const i = order.indexOf(key);
	return i === -1 ? order.length : i;
}

type WithoutChild<T> = T extends { child?: unknown } ? Omit<T, 'child'> : T;
export type WithoutChildren<T> = T extends { children?: unknown } ? Omit<T, 'children'> : T;
export type WithoutChildrenOrChild<T> = WithoutChildren<WithoutChild<T>>;
export type WithElementRef<T, U extends HTMLElement = HTMLElement> = T & { ref?: U | null };
