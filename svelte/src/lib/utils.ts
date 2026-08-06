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
