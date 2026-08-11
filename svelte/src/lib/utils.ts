import { type ClassValue, clsx } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
	return twMerge(clsx(inputs));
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
	return `${value.toFixed(value >= 100 ? 0 : 1)} ${unit}`;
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
		? parsed.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
		: '—';
}

/** An instant as a date only — when the time of day is noise (a project's
 *  creation date in the switcher). Same parsing rules as {@link formatDateTime}. */
export function formatDate(value: string | null | undefined): string {
	const parsed = value == null ? null : new Date(value);
	return parsed && !Number.isNaN(parsed.getTime())
		? parsed.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })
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
		? parsed.toLocaleTimeString(undefined, { timeStyle: 'short' })
		: '';
}

/** A CALENDAR date (`1975-01-01`) — not an instant, and that is the whole point.
 *  `new Date('1975-01-01')` parses as UTC midnight, which renders as the
 *  PREVIOUS day everywhere west of Greenwich. Built as a local date instead. */
export function formatCalendarDate(value: string | null | undefined): string {
	if (!value) return '—';
	const [y, m, d] = value.split('-').map(Number);
	if (!y || !m || !d) return value;
	return new Date(y, m - 1, d).toLocaleDateString(undefined, {
		year: 'numeric',
		month: 'short',
		day: 'numeric'
	});
}

/** Compact number format for axis/legend/badge labels: `1.2M`, `3.4k`, else a
 *  thousands-grouped integer. The single copy — used by the graduated legend, the
 *  distribution chart, and the benchmark card. */
export function compact(n: number): string {
	if (!Number.isFinite(n)) return '—';
	const abs = Math.abs(n);
	if (abs >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, '') + 'M';
	if (abs >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, '') + 'k';
	return Math.round(n).toLocaleString();
}

/** Parse a number input's string value: blank ⇄ `null`, else `Number()`. The single
 *  copy — used by the nullable numeric fields across the settings editors. */
export function numberOrNull(value: string): number | null {
	const trimmed = value.trim();
	return trimmed === '' ? null : Number(trimmed);
}

/** Rank `key` by its position in a declarative display order; unknown keys sort
 *  last (stable). The one presentation-ordering primitive — shared by the
 *  indicator families (`FAMILY_ORDER`) and the ingest checklist (`STEP_ORDER`)
 *  so both order the same way and differ only in *what* they declare. */
export function rankIn(order: readonly string[], key: string): number {
	const i = order.indexOf(key);
	return i === -1 ? order.length : i;
}

export type WithoutChild<T> = T extends { child?: unknown } ? Omit<T, 'child'> : T;
export type WithoutChildren<T> = T extends { children?: unknown } ? Omit<T, 'children'> : T;
export type WithoutChildrenOrChild<T> = WithoutChildren<WithoutChild<T>>;
export type WithElementRef<T, U extends HTMLElement = HTMLElement> = T & { ref?: U | null };
