import { describe, expect, test } from 'vitest';
import { compact, formatBytes, formatHeadline, formatNumber, formatVintage } from './utils';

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
	test('says which vintage was used and, when it differs, the project target year', () => {
		expect(formatVintage({ year: 2020 })).toBe('2020');
		expect(formatVintage({ year: 2025 }, 2025)).toBe('2025');
		expect(formatVintage({ year: 2025, projection: true }, 2026)).toBe(
			'2025 (projection) · target year 2026'
		);
		expect(formatVintage({ year: 2020 }, null)).toBe('2020');
		// A publisher that does not say leaves the flag unknown: nothing is claimed.
		expect(formatVintage({ year: 2025, projection: null }, 2025)).toBe('2025');
	});
});

describe('formatHeadline', () => {
	test('a count of people is shown in full, rounded to a whole person', () => {
		expect(formatHeadline(399472.5779, 'people')).toBe('399,473');
		expect(formatHeadline(1_200_000.4, 'residents')).toBe('1,200,000');
		expect(formatHeadline(7.6, 'people')).toBe('8');
		// A density is not a count: it follows the general rule.
		expect(formatHeadline(1900, 'people per km²')).toBe('1.9k');
	});

	test('a share reads to a tenth, always', () => {
		expect(formatHeadline(98, '% with access')).toBe('98.0');
		expect(formatHeadline(72.46, ' % of people')).toBe('72.5');
		expect(formatHeadline(0.04, '% with access')).toBe('0.0');
	});

	test('a small headline keeps its significant digits (compact would read 0 and 100)', () => {
		expect(formatHeadline(0.4353)).toBe('0.44');
		expect(formatHeadline(99.6)).toBe('99.6');
		expect(formatHeadline(12.34)).toBe('12.3');
		expect(formatHeadline(250.4)).toBe('250');
	});

	test('below 1 a headline keeps two significant figures, however small', () => {
		expect(formatHeadline(0.000671)).toBe('0.00067');
		expect(formatHeadline(0.0456)).toBe('0.046');
		expect(formatHeadline(-0.0456)).toBe('-0.046');
		expect(formatHeadline(0)).toBe('0');
	});

	test('a large non-count headline is compact; a non-finite one is a dash', () => {
		expect(formatHeadline(3400)).toBe('3.4k');
		expect(formatHeadline(2_500_000, 'm²')).toBe('2.5M');
		expect(formatHeadline(Number.NaN)).toBe('—');
	});
});
