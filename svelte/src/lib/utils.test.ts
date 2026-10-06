import { describe, expect, test } from 'vitest';
import { compact, formatBytes, formatNumber, formatVintage } from './utils';

describe('locale-aware formatters', () => {
	test('uses the application locale rather than the host default', () => {
		expect(formatNumber(1234.5, { maximumFractionDigits: 1 })).toBe('1,234.5');
	});

	test('keeps byte and compact formats bounded and readable', () => {
		expect(formatBytes(1536)).toBe('1.5 KB');
		expect(compact(3400)).toBe('3.4k');
		expect(compact(Number.NaN)).toBe('—');
	});
});

describe('formatVintage', () => {
	test('says which vintage was used and, when it differs, what was asked for', () => {
		expect(formatVintage({ year: 2020 })).toBe('2020');
		expect(formatVintage({ year: 2025, requested_year: 2025 })).toBe('2025');
		expect(formatVintage({ year: 2025, requested_year: 2026, projection: true })).toBe(
			'2025 (projection) · asked for 2026'
		);
		expect(formatVintage({ year: 2020, requested_year: null })).toBe('2020');
	});
});
